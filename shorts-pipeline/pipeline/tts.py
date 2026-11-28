import base64
import os
from pathlib import Path
from google import genai

DEFAULT_STYLE = os.environ.get(
    "TTS_STYLE",
    "Warm, engaging, friendly conversational tone with crisp, natural pacing for a tennis YouTube Short",
)


def generate_voiceover(script_text: str, out_wav: Path, voice: str = "Algenib") -> Path:
    client = genai.Client(
        api_key=os.environ["GEMINI_API_KEY"],
        http_options={"api_version": "v1beta"},
    )

    interaction = client.interactions.create(
        model="gemini-3.8-flash-tts",
        input=[{
            "type": "user_input",
            "content": [{
                "type": "text",
                "text": script_text,
                "annotations": [{
                    "type": "speech_metadata",
                    "style": DEFAULT_STYLE,
                }],
            }],
        }],
        response_format={"type": "audio"},
        generation_config={"speech_config": [{"voice": voice}]},
    )

    output_audio = interaction.output_audio
    if not output_audio or not output_audio.data:
        raise RuntimeError("Gemini TTS returned no audio bytes.")

    out_wav.write_bytes(base64.b64decode(output_audio.data))
    return out_wav
