import io
import os
from pathlib import Path
import requests
from PIL import Image, ImageOps

TARGET_SIZE = (1080, 1920)
BLOCKED_DOMAINS = (
    "gettyimages.",
    "alamy.",
    "shutterstock.",
    "istockphoto.",
    "dreamstime.",
    "123rf.",
    "depositphotos.",
    "vecteezy.",
)
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; TennisShortsBot/1.0)"}


def center_crop_vertical(img: Image.Image, out_path: Path) -> Path:
    img = ImageOps.exif_transpose(img).convert("RGB")
    cropped = ImageOps.fit(img, TARGET_SIZE, method=Image.Resampling.LANCZOS, centering=(0.5, 0.35))
    cropped.save(out_path, format="JPEG", quality=92)
    return out_path


def _serper_image_search(query: str) -> list[dict]:
    resp = requests.post(
        "https://google.serper.dev/images",
        headers={"X-API-KEY": os.environ["SERPER_API_KEY"], "Content-Type": "application/json"},
        json={"q": query, "num": 10},
        timeout=15,
    )
    resp.raise_for_status()
    return resp.json().get("images", [])


def fetch_scene_images(
    scenes: list,
    out_dir: Path,
    custom_images: list[Path] | None = None,
) -> tuple[list[Path], list[dict]]:
    out_dir.mkdir(parents=True, exist_ok=True)
    custom_queue = list(custom_images or [])
    used_urls: set[str] = set()
    image_paths: list[Path] = []
    manifest: list[dict] = []

    for idx, scene in enumerate(scenes):
        out_path = out_dir / f"scene_{idx:03d}.jpg"

        # Use user-supplied custom images first if any were dropped in a subfolder
        if custom_queue:
            src = custom_queue.pop(0)
            with Image.open(src) as img:
                center_crop_vertical(img, out_path)
            image_paths.append(out_path)
            manifest.append({"scene": idx, "source": f"custom:{src.name}", "query": scene.image_query})
            continue

        candidates = _serper_image_search(scene.image_query)
        saved_url = None

        for cand in candidates:
            url = cand.get("imageUrl", "")
            if not url or url in used_urls:
                continue
            if any(bad in url.lower() for bad in BLOCKED_DOMAINS):
                continue
            if cand.get("imageWidth", 0) < 600:
                continue

            try:
                r = requests.get(url, headers=HEADERS, timeout=10)
                r.raise_for_status()
                with Image.open(io.BytesIO(r.content)) as img:
                    if img.width < 600 or img.height < 400:
                        continue
                    center_crop_vertical(img, out_path)
                used_urls.add(url)
                saved_url = url
                break
            except Exception:
                continue

        if not saved_url:
            raise RuntimeError(f"Could not download a clean image for scene {idx}: {scene.image_query}")

        image_paths.append(out_path)
        manifest.append({"scene": idx, "source": saved_url, "query": scene.image_query})

    return image_paths, manifest
