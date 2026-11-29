import io
import os
import re
from pathlib import Path
import cv2
import numpy as np
import requests
from PIL import Image, ImageOps, UnidentifiedImageError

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

_FRONTAL_CASCADE = cv2.CascadeClassifier(
    cv2.data.haarcascades + "haarcascade_frontalface_default.xml"
)
_PROFILE_CASCADE = cv2.CascadeClassifier(
    cv2.data.haarcascades + "haarcascade_profileface.xml"
)


def _detect_subject_center(img: Image.Image) -> tuple[float, float]:
    """Return normalized (cx, cy) focusing on the player's face or visual subject."""
    rgb = np.array(img)
    h, w = rgb.shape[:2]
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)

    faces = _FRONTAL_CASCADE.detectMultiScale(
        gray, scaleFactor=1.1, minNeighbors=5, minSize=(int(w * 0.05), int(h * 0.05))
    )
    if len(faces) == 0:
        faces = _PROFILE_CASCADE.detectMultiScale(
            gray, scaleFactor=1.1, minNeighbors=4, minSize=(int(w * 0.05), int(h * 0.05))
        )

    if len(faces) > 0:
        x, y, fw, fh = max(faces, key=lambda b: b[2] * b[3])
        cx = (x + fw / 2.0) / w
        cy = (y + fh / 2.0) / h
        return float(np.clip(cx, 0.12, 0.88)), float(np.clip(cy, 0.15, 0.70))

    small = cv2.resize(gray, (160, max(40, int(160 * h / w))))
    gx = cv2.Sobel(small, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(small, cv2.CV_32F, 0, 1, ksize=3)
    mag = cv2.magnitude(gx, gy)
    sh, sw = mag.shape
    mag[int(sh * 0.85) :, :] *= 0.3

    col_weights = mag.sum(axis=0)
    row_weights = mag.sum(axis=1)
    if col_weights.sum() > 0 and row_weights.sum() > 0:
        cx = float((np.arange(sw) * col_weights).sum() / col_weights.sum() / sw)
        cy = float((np.arange(sh) * row_weights).sum() / row_weights.sum() / sh)
        return float(np.clip(cx, 0.18, 0.82)), float(np.clip(cy, 0.20, 0.65))

    return 0.5, 0.35


def smart_crop_vertical(
    img: Image.Image, out_path: Path
) -> tuple[Path, tuple[float, float]]:
    img = ImageOps.exif_transpose(img).convert("RGB")
    cx, cy = _detect_subject_center(img)
    cropped = ImageOps.fit(
        img,
        TARGET_SIZE,
        method=Image.Resampling.LANCZOS,
        centering=(cx, cy),
    )
    cropped.save(out_path, format="JPEG", quality=92)
    return out_path, (round(cx, 2), round(cy, 2))


def _serper_image_search(query: str) -> list[dict]:
    resp = requests.post(
        "https://google.serper.dev/images",
        headers={"X-API-KEY": os.environ["SERPER_API_KEY"], "Content-Type": "application/json"},
        json={"q": query, "num": 12},
        timeout=15,
    )
    resp.raise_for_status()
    images = resp.json().get("images", [])

    def _rank(item_with_idx):
        idx, cand = item_with_idx
        w = cand.get("imageWidth", 0) or 1
        h = cand.get("imageHeight", 0) or 1
        aspect = w / h
        portrait_bonus = -2.0 if aspect <= 1.05 else (0.0 if aspect <= 1.6 else 2.0)
        return idx + portrait_bonus

    return [cand for _, cand in sorted(enumerate(images), key=_rank)]


def _image_search_queries(query: str) -> list[str]:
    modifiers = {
        "close",
        "close-up",
        "dust",
        "explosion",
        "high",
        "macro",
        "motion",
        "shot",
        "slow",
        "speed",
        "up",
    }
    terms = re.findall(r"[\w'-]+", query)
    simplified = " ".join(term for term in terms if term.lower() not in modifiers)
    queries = [query]
    if simplified and simplified.casefold() != query.casefold():
        queries.append(simplified)
    return queries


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

        if custom_queue:
            src = custom_queue.pop(0)
            with Image.open(src) as img:
                _, focus = smart_crop_vertical(img, out_path)
            image_paths.append(out_path)
            manifest.append(
                {"scene": idx, "source": f"custom:{src.name}", "query": scene.image_query, "focus": focus}
            )
            continue

        saved_url = None
        saved_focus = (0.5, 0.35)
        candidate_count = 0
        failures: list[str] = []

        for search_query in _image_search_queries(scene.image_query):
            candidates = _serper_image_search(search_query)
            candidate_count += len(candidates)

            for cand in candidates:
                url = cand.get("imageUrl", "")
                if not url or url in used_urls:
                    continue
                if any(bad in url.lower() for bad in BLOCKED_DOMAINS):
                    continue
                image_width = cand.get("imageWidth")
                if image_width is not None and image_width < 600:
                    continue

                try:
                    r = requests.get(url, headers=HEADERS, timeout=10)
                    r.raise_for_status()
                    with Image.open(io.BytesIO(r.content)) as img:
                        if img.width < 600 or img.height < 400:
                            continue
                        _, saved_focus = smart_crop_vertical(img, out_path)
                    used_urls.add(url)
                    saved_url = url
                    break
                except (
                    requests.RequestException,
                    UnidentifiedImageError,
                    OSError,
                    cv2.error,
                ) as error:
                    failures.append(f"{type(error).__name__}: {error}")

            if saved_url:
                break

        if not saved_url:
            failure_details = "; ".join(failures[-3:]) or "no eligible image results"
            raise RuntimeError(
                f"Could not download a clean image for scene {idx} after "
                f"{candidate_count} candidates: {scene.image_query}. "
                f"Last errors: {failure_details}"
            )

        image_paths.append(out_path)
        manifest.append(
            {"scene": idx, "source": saved_url, "query": scene.image_query, "focus": saved_focus}
        )

    return image_paths, manifest
