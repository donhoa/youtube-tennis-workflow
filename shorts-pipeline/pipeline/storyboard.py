import os
from pydantic import BaseModel, Field
from google import genai


class Scene(BaseModel):
    narration: str = Field(description="Exact verbatim excerpt from the script for this scene.")
    image_query: str = Field(description="Specific Google Image search query for a tennis photo.")


class Storyboard(BaseModel):
    scenes: list[Scene]


def build_storyboard(script_text: str) -> list[Scene]:
    client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
    prompt = f"""
Break the following tennis YouTube Short script into sequential visual scenes.
Rules:
- Every word of the original script must appear verbatim across the scenes in order (do not rewrite or drop words).
- Aim for 10 to 20 words per scene (roughly 3 to 5 seconds of speech each).
- For each scene, write a crisp, specific Google Image search query depicting the exact tennis player, tournament, shot, or court mentioned (e.g., "Carlos Alcaraz Wimbledon 2024 forehand match action").
- Prefer action photography queries; avoid words like "wallpaper", "meme", or "vector".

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
