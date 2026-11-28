import os
from pathlib import Path
from google import genai
from google.genai import types

DEFAULT_STYLE = os.environ.get(
    "TTS_STYLE",
    "Warm, engaging, friendly conversational tone with crisp, natural pacing for a tennis YouTube Short",
)


def generate_voiceover(script_text: str, out_wav: Path, voice: str = "Algenib") -> Path:
    client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])

    response = client.models.generate_content(
        model="gemini-3.8-flash-tts",
        contents=[
            types.Content(
                role="user",
                parts=[
                    types.Part(
                        text=script_text,
                        speech_metadata=types.SpeechMetadata(style=DEFAULT_STYLE),
                    )
                ],
            )
        ],
        config=types.GenerateContentConfig(
            response_modalities=["AUDIO"],
            speech_config=types.SpeechConfig(
                voice_config=types.VoiceConfig(voice=voice)
            ),
        ),
    )

    audio_bytes = None
    for part in response.candidates[0].content.parts:
        if part.inline_data and part.inline_data.data:
            audio_bytes = part.inline_data.data
            break

    if not audio_bytes:
        raise RuntimeError("Gemini TTS returned no audio bytes.")

    out_wav.write_bytes(audio_bytes)
    return out_wav
