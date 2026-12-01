import os
import re
import struct
from pathlib import Path
from google import genai
from google.genai import types


DEFAULT_TTS_STYLE = "warm and neutral delivery with micro-pauses"
DEFAULT_TTS_TEMPERATURE = 1.0


def _convert_to_wav(audio_data: bytes, mime_type: str) -> bytes:
    if "wav" in mime_type.lower():
        return audio_data

    rate_match = re.search(r"rate=(\d+)", mime_type, flags=re.IGNORECASE)
    bits_match = re.search(r"audio/L(\d+)", mime_type, flags=re.IGNORECASE)
    sample_rate = int(rate_match.group(1)) if rate_match else 24000
    bits_per_sample = int(bits_match.group(1)) if bits_match else 16
    channels = 1
    block_align = channels * bits_per_sample // 8
    byte_rate = sample_rate * block_align
    data_size = len(audio_data)

    wav_header = struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF",
        36 + data_size,
        b"WAVE",
        b"fmt ",
        16,
        1,
        channels,
        sample_rate,
        byte_rate,
        block_align,
        bits_per_sample,
        b"data",
        data_size,
    )
    return wav_header + audio_data


def _tts_settings() -> tuple[str, float]:
    raw_style = os.environ.get("TTS_STYLE")
    style = DEFAULT_TTS_STYLE if raw_style is None else raw_style.strip()
    raw_temp = (os.environ.get("TTS_TEMPERATURE") or "").strip()
    return style, float(raw_temp) if raw_temp else DEFAULT_TTS_TEMPERATURE


def _build_text_part(script_text: str, style: str) -> types.Part:
    # The script stays verbatim: the TTS model reads any prepended text aloud.
    if style:
        return types.Part(
            text=script_text,
            speech_metadata=types.SpeechMetadata(style=style),
        )
    return types.Part.from_text(text=script_text)


def generate_voiceover(script_text: str, out_wav: Path, voice: str = "Algenib") -> Path:
    client = genai.Client(
        api_key=os.environ["GEMINI_API_KEY"],
        http_options=types.HttpOptions(api_version="v1beta"),
    )

    style, temperature = _tts_settings()
    print(
        f"TTS config: voice={voice}, temperature={temperature}, style={style or '<none>'}"
    )
    text_part = _build_text_part(script_text, style)

    audio_data = bytearray()
    mime_type = "audio/L16;rate=24000"
    chunks = client.models.generate_content_stream(
        model="gemini-3.8-flash-lite-tts",
        contents=[types.Content(role="user", parts=[text_part])],
        config=types.GenerateContentConfig(
            temperature=temperature,
            response_modalities=["AUDIO"],
            speech_config=types.SpeechConfig(
                voice_config=types.VoiceConfig(
                    prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=voice)
                )
            ),
        ),
    )

    for chunk in chunks:
        if not chunk.parts:
            continue
        inline_data = chunk.parts[0].inline_data
        if inline_data and inline_data.data:
            audio_data.extend(inline_data.data)
            mime_type = inline_data.mime_type or mime_type

    if not audio_data:
        raise RuntimeError("Gemini TTS returned no audio bytes.")

    out_wav.write_bytes(_convert_to_wav(bytes(audio_data), mime_type))
    return out_wav
