import subprocess
from pathlib import Path

TRANSITIONS = [
    "smoothleft",
    "smoothright",
    "smoothup",
    "slideleft",
    "slideright",
    "zoomin",
]


def render_short(
    image_paths: list[Path],
    durations: list[float],
    audio_path: Path,
    ass_path: Path,
    out_mp4: Path,
    fade_sec: float = 0.30,
    fps: int = 30,
) -> Path:
    if not image_paths:
        raise ValueError("At least one image is required to render a short.")
    if len(image_paths) != len(durations):
        raise ValueError("image_paths and durations must have the same length.")
    if any(duration <= 0 for duration in durations):
        raise ValueError("All scene durations must be greater than zero.")

    cut_fades = [
        0.0
        if min(durations[idx], durations[idx + 1]) < 1.0
        else fade_sec
        for idx in range(len(durations) - 1)
    ]

    cmd = ["ffmpeg", "-y"]
    for img in image_paths:
        cmd.extend(["-i", str(img)])

    audio_idx = len(image_paths)
    cmd.extend(["-i", str(audio_path)])

    filters = []
    for idx, dur in enumerate(durations):
        clip_dur = (
            dur + cut_fades[idx]
            if idx < len(image_paths) - 1
            else dur + 0.25
        )
        frames = max(1, int(round(clip_dur * fps)))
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
        for idx in range(1, len(image_paths)):
            previous_label = "v0" if idx == 1 else f"x{idx - 1}"
            cut_fade = cut_fades[idx - 1]
            if cut_fade == 0.0:
                filters.append(
                    f"[{previous_label}][v{idx}]concat=n=2:v=1:a=0[x{idx}]"
                )
            else:
                transition = TRANSITIONS[(idx - 1) % len(TRANSITIONS)]
                filters.append(
                    f"[{previous_label}][v{idx}]xfade=transition={transition}:"
                    f"duration={cut_fade:.3f}:offset={offset:.3f}[x{idx}]"
                )
            if idx < len(image_paths) - 1:
                offset += durations[idx]
        last_label = f"x{len(image_paths) - 1}"

    # Burn in ASS captions
    escaped_ass = str(ass_path).replace("\\", "/").replace(":", "\\:")
    fonts_dir = Path(__file__).resolve().parent.parent / "fonts"
    fonts_option = ""
    if fonts_dir.is_dir():
        escaped_fonts = str(fonts_dir).replace("\\", "/").replace(":", "\\:")
        fonts_option = f":fontsdir='{escaped_fonts}'"
    filters.append(f"[{last_label}]ass=filename='{escaped_ass}'{fonts_option}[vout]")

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
