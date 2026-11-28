import re
from pathlib import Path
from faster_whisper import WhisperModel

ASS_HEADER = """[Script Info]
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920
WrapStyle: 2

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,DejaVu Sans,78,&H00FFFFFF,&H0000FFFF,&H00000000,&H64000000,-1,0,0,0,100,100,0,0,1,6,2,2,80,80,380,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""


def _fmt_ass_time(sec: float) -> str:
    h = int(sec // 3600)
    m = int((sec % 3600) // 60)
    s = sec % 60
    return f"{h}:{m:02d}:{s:05.2f}"


def transcribe_and_align(wav_path: Path, scenes: list, out_ass: Path) -> tuple[list[float], float]:
    model = WhisperModel("base.en", device="cpu", compute_type="int8")
    segments, info = model.transcribe(str(wav_path), word_timestamps=True)
    total_duration = float(info.duration)

    words = []
    for seg in segments:
        if seg.words:
            for w in seg.words:
                txt = w.word.strip()
                if txt:
                    words.append({"text": txt, "start": w.start, "end": w.end})

    # Build 3-word caption chunks
    lines = [ASS_HEADER]
    chunk_size = 3
    for i in range(0, len(words), chunk_size):
        chunk = words[i : i + chunk_size]
        start = _fmt_ass_time(chunk[0]["start"])
        end = _fmt_ass_time(chunk[-1]["end"])
        text = " ".join(w["text"] for w in chunk).replace("{", "").replace("}", "")
        lines.append(f"Dialogue: 0,{start},{end},Default,,0,0,0,,{text.upper()}")

    out_ass.write_text("\n".join(lines), encoding="utf-8")

    # Align storyboard scenes proportionally to Whisper word timestamps
    scene_word_counts = [max(1, len(re.findall(r"\w+", s.narration))) for s in scenes]
    total_scene_words = sum(scene_word_counts)

    durations: list[float] = []
    cursor_time = 0.0
    cum_words = 0

    for idx, count in enumerate(scene_word_counts):
        cum_words += count
        if idx == len(scene_word_counts) - 1:
            end_time = total_duration
        elif words:
            word_idx = min(len(words) - 1, int((cum_words / total_scene_words) * len(words)))
            end_time = max(cursor_time + 1.5, words[word_idx]["end"])
        else:
            end_time = total_duration * (cum_words / total_scene_words)

        durations.append(round(end_time - cursor_time, 3))
        cursor_time = end_time

    return durations, total_duration
