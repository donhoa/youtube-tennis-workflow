import difflib
import re
from pathlib import Path
from faster_whisper import WhisperModel

ASS_HEADER = """[Script Info]
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920
WrapStyle: 0

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: BoxBg,Montserrat,72,&HFF000000,&HFF000000,&H48100C0C,&H00000000,-1,0,0,0,100,100,0,0,3,18,0,2,95,95,380,1
Style: TextFg,Montserrat,72,&H00FFFFFF,&H0066D1FF,&H00000000,&H00000000,-1,0,0,0,100,100,0,0,1,0,0,2,95,95,380,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""

WHITE_TAG = r"{\c&H00FFFFFF&}"
GOLD_TAG = r"{\c&H0066D1FF&}"


def _fmt_ass_time(sec: float) -> str:
    sec = max(0.0, sec)
    h = int(sec // 3600)
    m = int((sec % 3600) // 60)
    s = sec % 60
    return f"{h}:{m:02d}:{s:05.2f}"


def _normalize(token: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", token.lower())


_ONES = (
    "zero one two three four five six seven eight nine ten eleven twelve "
    "thirteen fourteen fifteen sixteen seventeen eighteen nineteen"
).split()
_TENS = "_ _ twenty thirty forty fifty sixty seventy eighty ninety".split()


def _int_to_words(n: int) -> str:
    if n < 20:
        return _ONES[n]
    if n < 100:
        return _TENS[n // 10] + (f" {_ONES[n % 10]}" if n % 10 else "")
    if n < 1000:
        rest = f" {_int_to_words(n % 100)}" if n % 100 else ""
        return f"{_ONES[n // 100]} hundred{rest}"
    if n < 10000:
        if 1100 <= n <= 2099 and n % 100 and n % 1000 >= 100:
            low = n % 100
            low_words = _int_to_words(low) if low >= 10 else f"oh {_ONES[low]}"
            return f"{_int_to_words(n // 100)} {low_words}"
        rest = f" {_int_to_words(n % 1000)}" if n % 1000 else ""
        return f"{_ONES[n // 1000]} thousand{rest}"
    return " ".join(_ONES[int(d)] for d in str(n))


def _normalize_for_alignment(token: str) -> str:
    """Spoken-word form of a token, used only for matching (never displayed)."""
    text = token.lower().replace("%", " percent ")
    text = re.sub(r"[-\u2010-\u2015\u2212/]+", " ", text)
    text = re.sub(r"\d+", lambda m: f" {_int_to_words(int(m.group()))} ", text)
    text = re.sub(r"[^a-z\s]+", "", text)
    return " ".join(text.split())


def _tokenize_script(script_text: str) -> list[str]:
    """Split script on whitespace while keeping hyphenated words and abbreviations intact."""
    raw_tokens = script_text.split()
    tokens: list[str] = []
    for tok in raw_tokens:
        cleaned = tok.strip("“”\"'()[]—–")
        if cleaned:
            tokens.append(cleaned)
    return tokens


def _align_script_to_whisper(
    script_tokens: list[str],
    whisper_words: list[dict],
    total_duration: float,
) -> list[dict]:
    """Map script tokens onto Whisper timestamps using SequenceMatcher."""
    if not script_tokens:
        return []
    if not whisper_words:
        step = total_duration / len(script_tokens)
        return [
            {"text": token, "start": index * step, "end": (index + 1) * step}
            for index, token in enumerate(script_tokens)
        ]

    # Digits expand to spoken words on both sides; each script token owns a run
    # of sub-words that is merged back into one displayed token afterwards.
    script_normalized: list[str] = []
    owners: list[int] = []
    for t_idx, token in enumerate(script_tokens):
        subs = _normalize_for_alignment(token).split() or [_normalize(token)]
        script_normalized.extend(subs)
        owners.extend([t_idx] * len(subs))
    whisper_flat: list[dict] = []
    whisper_normalized: list[str] = []
    for word in whisper_words:
        subs = _normalize_for_alignment(word["text"]).split() or [
            _normalize(word["text"])
        ]
        for sub in subs:
            whisper_normalized.append(sub)
            whisper_flat.append(word)
    whisper_words = whisper_flat
    script_tokens_orig = script_tokens
    script_tokens = script_normalized
    matcher = difflib.SequenceMatcher(
        None, script_normalized, whisper_normalized, autojunk=False
    )
    aligned: list[dict | None] = [None] * len(script_tokens)

    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            for offset in range(i2 - i1):
                word = whisper_words[j1 + offset]
                aligned[i1 + offset] = {
                    "text": script_tokens[i1 + offset],
                    "start": word["start"],
                    "end": word["end"],
                }
        elif tag == "replace":
            span_start = whisper_words[j1]["start"]
            span_end = whisper_words[j2 - 1]["end"]
            count = i2 - i1
            step = max(0.05, (span_end - span_start) / count)
            for offset in range(count):
                aligned[i1 + offset] = {
                    "text": script_tokens[i1 + offset],
                    "start": span_start + offset * step,
                    "end": span_start + (offset + 1) * step,
                }

    index = 0
    while index < len(aligned):
        if aligned[index] is not None:
            index += 1
            continue
        start_index = index
        while index < len(aligned) and aligned[index] is None:
            index += 1
        end_index = index

        prev_end = aligned[start_index - 1]["end"] if start_index > 0 else 0.0
        next_start = aligned[end_index]["start"] if end_index < len(aligned) else total_duration
        span = max(0.05 * (end_index - start_index), next_start - prev_end)
        step = span / (end_index - start_index)
        for offset, token_index in enumerate(range(start_index, end_index)):
            aligned[token_index] = {
                "text": script_tokens[token_index],
                "start": prev_end + offset * step,
                "end": prev_end + (offset + 1) * step,
            }

    merged: list[dict] = []
    last_owner = -1
    for item, owner in zip(aligned, owners):
        if owner == last_owner:
            merged[-1]["end"] = max(merged[-1]["end"], float(item["end"]))
            continue
        last_owner = owner
        merged.append(
            {
                "text": script_tokens_orig[owner],
                "start": float(item["start"]),
                "end": float(item["end"]),
            }
        )

    result: list[dict] = []
    for item in merged:
        start = item["start"]
        end = item["end"]
        if result and start < result[-1]["end"]:
            start = result[-1]["end"]
        if end <= start + 0.04:
            end = start + 0.04
        result.append(
            {"text": item["text"], "start": start, "end": min(total_duration, end)}
        )

    return result


def _clean_display_word(word: str) -> str:
    return word.replace("{", "").replace("}", "")


def _group_words_into_chunks(
    words: list[dict], max_words: int = 3, max_chars: int = 16
) -> list[list[dict]]:
    chunks: list[list[dict]] = []
    chunk: list[dict] = []
    char_count = 0

    for word in words:
        text = word["text"]
        next_char_count = char_count + (1 if chunk else 0) + len(text)
        if chunk and (len(chunk) >= max_words or next_char_count > max_chars):
            chunks.append(chunk)
            chunk = []
            char_count = 0

        chunk.append(word)
        char_count += (1 if len(chunk) > 1 else 0) + len(text)
        if re.search(r"""[.!?]["'”’)\]}]*$""", text):
            chunks.append(chunk)
            chunk = []
            char_count = 0

    if chunk:
        chunks.append(chunk)
    return chunks


def _build_dialogue_lines(aligned_words: list[dict]) -> list[str]:
    """One seamless tag-free box event per chunk, plus per-word highlight text events."""
    lines: list[str] = []
    for chunk in _group_words_into_chunks(aligned_words):
        chunk_start = chunk[0]["start"]
        chunk_end = chunk[-1]["end"]
        plain_text = " ".join(_clean_display_word(word["text"]) for word in chunk)
        lines.append(
            f"Dialogue: 0,{_fmt_ass_time(chunk_start)},{_fmt_ass_time(chunk_end)},BoxBg,,0,0,0,,{plain_text}"
        )
        for active_idx, active_word in enumerate(chunk):
            ev_start = active_word["start"]
            if active_idx < len(chunk) - 1:
                ev_end = max(active_word["end"], chunk[active_idx + 1]["start"])
            else:
                ev_end = active_word["end"]

            rendered_parts = []
            for j, word in enumerate(chunk):
                tag = GOLD_TAG if j == active_idx else WHITE_TAG
                rendered_parts.append(f"{tag}{_clean_display_word(word['text'])}")

            lines.append(
                f"Dialogue: 1,{_fmt_ass_time(ev_start)},{_fmt_ass_time(ev_end)},TextFg,,0,0,0,,{' '.join(rendered_parts)}"
            )
    return lines


def transcribe_and_align(
    wav_path: Path,
    script_text: str,
    scenes: list,
    out_ass: Path,
) -> tuple[list[float], float]:
    model = WhisperModel("base.en", device="cpu", compute_type="int8")
    segments, info = model.transcribe(
        str(wav_path),
        word_timestamps=True,
        initial_prompt=script_text,
    )
    total_duration = float(info.duration)

    whisper_words = []
    for seg in segments:
        if seg.words:
            for w in seg.words:
                txt = w.word.strip()
                if txt:
                    whisper_words.append(
                        {"text": txt, "start": float(w.start), "end": float(w.end)}
                    )

    aligned_words = _align_script_to_whisper(
        _tokenize_script(script_text), whisper_words, total_duration
    )

    lines = _build_dialogue_lines(aligned_words)

    out_ass.write_text("\n".join([ASS_HEADER, *lines]), encoding="utf-8")

    # Align storyboard scene cuts to the script word timestamps
    scene_word_counts = [max(1, len(_tokenize_script(scene.narration))) for scene in scenes]
    total_scene_words = sum(scene_word_counts)

    if not scene_word_counts:
        return [], total_duration

    minimum_scene_duration = 0.30
    if total_duration < len(scene_word_counts) * minimum_scene_duration:
        raise RuntimeError(
            f"Audio duration {total_duration:.3f}s is too short for "
            f"{len(scene_word_counts)} scenes at the {minimum_scene_duration:.2f}s minimum."
        )

    durations: list[float] = []
    cursor_time = 0.0
    cum_words = 0

    for idx, count in enumerate(scene_word_counts):
        cum_words += count
        if idx == len(scene_word_counts) - 1:
            end_time = total_duration
        elif aligned_words:
            word_idx = min(len(aligned_words) - 1, cum_words - 1)
            end_time = aligned_words[word_idx]["end"]
        else:
            end_time = total_duration * (cum_words / total_scene_words)

        if idx < len(scene_word_counts) - 1:
            remaining_scenes = len(scene_word_counts) - idx - 1
            latest_end = min(
                total_duration - 0.15,
                total_duration - remaining_scenes * minimum_scene_duration,
            )
            end_time = min(
                max(cursor_time + minimum_scene_duration, end_time),
                latest_end,
            )

        duration = end_time - cursor_time
        if duration < minimum_scene_duration:
            raise RuntimeError(
                f"Scene {idx + 1} duration {duration:.3f}s is below the "
                f"{minimum_scene_duration:.2f}s minimum."
            )
        durations.append(round(duration, 3))
        cursor_time = end_time

    return durations, total_duration
