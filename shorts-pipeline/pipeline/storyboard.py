import os
from pydantic import BaseModel, Field
from google import genai


class Scene(BaseModel):
    narration: str = Field(description="Exact verbatim excerpt from the script for this scene.")
    image_query: str = Field(description="Specific Google Image search query for a tennis photo.")


class Storyboard(BaseModel):
    scenes: list[Scene]


def parse_manual_cuts(raw_script: str) -> tuple[str, list[Scene] | None]:
    if "//" not in raw_script:
        return raw_script.strip(), None

    segments = [segment.strip() for segment in raw_script.split("//") if segment.strip()]
    clean_script = " ".join(" ".join(segments).split())
    scenes = [
        Scene(narration=segment, image_query=f"custom scene {index + 1}")
        for index, segment in enumerate(segments)
    ]
    return clean_script, scenes


def build_storyboard(script_text: str) -> list[Scene]:
    client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
    prompt = f"""
Break the following tennis YouTube Short script into fast-paced sequential visual scenes.
Rules:
- Every word of the original script must appear verbatim across the scenes in order (do not rewrite or drop words).
- Keep each scene punchy: aim for 8 to 12 words per scene (roughly 2.5 to 3.5 seconds of speech each) so visuals change frequently.
- For each scene, write a short, clean 4 to 6 word editorial image search query naming the exact player and tournament or year when available (e.g., "Alexander Zverev US Open 2026", "Rafael Nadal US Open 2019").
- Avoid pose, bench, camera-angle, and long descriptive phrases that could return unrelated players.
- Prefer editorial sports photography; avoid words like "wallpaper", "meme", or "vector".

SCRIPT:
{script_text}
"""
    response = client.models.generate_content(
        model="gemini-3.8-flash",
        contents=prompt,
        config={
            "response_mime_type": "application/json",
            "response_schema": Storyboard,
        },
    )
    sb = Storyboard.model_validate_json(response.text)
    return sb.scenes
