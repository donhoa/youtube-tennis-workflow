import io
import os
import re
from pathlib import Path
import cv2
import numpy as np
import requests
from PIL import Image, ImageOps, UnidentifiedImageError

TARGET_SIZE = (1080, 1920)
BLOCKED_URL_SUBSTRINGS = (
    "gettyimages",
    "getty",
    "alamy.",
    "shutterstock.",
    "istockphoto.",
    "dreamstime.",
    "123rf.",
    "depositphotos.",
    "vecteezy.",
    "reutersconnect.com",
    "watermark",
    "ytimg.com",
    "pinimg.com",
    "s.yimg.com",
    "encrypted-tbn0.gstatic.com",
    "sportsorca.com",
)
_GENERIC_QUERY_WORDS = {
    "atp", "wta", "us", "open", "french", "australian", "wimbledon",
    "roland", "garros", "grand", "slam", "stadium", "court", "arthur",
    "ashe", "trophy", "tennis", "match", "action", "portrait", "photo",
    "editorial", "sports", "madrid", "rome", "paris", "cincinnati",
    "indian", "wells", "miami", "canada", "toronto", "montreal",
    "shanghai", "beijing", "tokyo", "doha", "dubai", "monte", "carlo",
    "queens", "halle",
}
_CAPITALIZED_WORD = re.compile(r"\b[A-Z][A-Za-z'-]*\b")
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; TennisShortsBot/1.0)"}

def _load_cascade(name: str) -> cv2.CascadeClassifier:
    return cv2.CascadeClassifier(cv2.data.haarcascades + name)


_FRONTAL_CASCADE = _load_cascade("haarcascade_frontalface_default.xml")
_FRONTAL_ALT2_CASCADE = _load_cascade("haarcascade_frontalface_alt2.xml")
_PROFILE_CASCADE = _load_cascade("haarcascade_profileface.xml")

_FOCUS_HINTS = (("_left", 0.25), ("_center", 0.50), ("_right", 0.75))


def _focus_from_filename(stem: str | None) -> tuple[float, float] | None:
    if not stem:
        return None
    lowered = stem.lower()
    for hint, fx in _FOCUS_HINTS:
        if hint in lowered:
            return fx, 0.30
    return None


def _detect_faces(gray: np.ndarray) -> list[tuple[float, float, float, float]]:
    """Run frontal/alt2/profile cascades (profile also on a flipped copy)."""
    h, w = gray.shape[:2]
    min_size = (max(24, int(w * 0.04)), max(24, int(h * 0.03)))
    flipped = cv2.flip(gray, 1)
    boxes: list[tuple[float, float, float, float]] = []

    for cascade in (_FRONTAL_CASCADE, _FRONTAL_ALT2_CASCADE):
        for x, y, fw, fh in cascade.detectMultiScale(
            gray, scaleFactor=1.1, minNeighbors=5, minSize=min_size
        ):
            boxes.append((x, y, fw, fh))
    for x, y, fw, fh in _PROFILE_CASCADE.detectMultiScale(
        gray, scaleFactor=1.1, minNeighbors=4, minSize=min_size
    ):
        boxes.append((x, y, fw, fh))
    for x, y, fw, fh in _PROFILE_CASCADE.detectMultiScale(
        flipped, scaleFactor=1.1, minNeighbors=4, minSize=min_size
    ):
        boxes.append((w - x - fw, y, fw, fh))

    return [
        (float(x), float(y), float(fw), float(fh))
        for x, y, fw, fh in boxes
        if fw >= 0.06 * w and fw >= 45
    ]


def _best_face(
    faces: list[tuple[float, float, float, float]], w: int
) -> tuple[float, float, float, float]:
    def score(box):
        x, _, fw, fh = box
        centrality = float(
            np.clip(1.0 - abs((x + fw / 2.0) / w - 0.5) * 1.4, 0.2, 1.0)
        )
        return fw * fh * centrality

    return max(faces, key=score)


def _detect_subject_center(img: Image.Image) -> tuple[float, float]:
    """Return normalized (cx, cy) focusing on the player's face or visual subject."""
    rgb = np.array(img)
    h, w = rgb.shape[:2]
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)

    faces = _detect_faces(gray)
    if faces:
        x, y, fw, fh = _best_face(faces, w)
        cx = (x + fw / 2.0) / w
        cy = (y + fh / 2.0) / h
        return float(np.clip(cx, 0.12, 0.88)), float(np.clip(cy, 0.15, 0.70))

    small = cv2.resize(gray, (160, max(40, int(160 * h / w))))
    gx = cv2.Sobel(small, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(small, cv2.CV_32F, 0, 1, ksize=3)
    mag = cv2.magnitude(gx, gy)
    sh, sw = mag.shape
    mag[int(sh * 0.85) :, :] *= 0.3

    xs = (np.arange(sw) + 0.5) / sw
    ys = (np.arange(sh) + 0.5) / sh
    prior = np.exp(
        -((xs[None, :] - 0.5) ** 2) / (2 * 0.24**2)
        - ((ys[:, None] - 0.38) ** 2) / (2 * 0.30**2)
    )
    mag = mag * prior

    col_weights = mag.sum(axis=0)
    row_weights = mag.sum(axis=1)
    if col_weights.sum() > 0 and row_weights.sum() > 0:
        cx = float((xs * col_weights).sum() / col_weights.sum())
        cy = float((ys * row_weights).sum() / row_weights.sum())
        return float(np.clip(cx, 0.25, 0.75)), float(np.clip(cy, 0.20, 0.65))

    return 0.5, 0.35


def smart_crop_vertical(
    img: Image.Image, out_path: Path, hint_name: str | None = None
) -> tuple[Path, tuple[float, float]]:
    img = ImageOps.exif_transpose(img).convert("RGB")
    focus = _focus_from_filename(Path(hint_name).stem if hint_name else None)
    cx, cy = focus if focus else _detect_subject_center(img)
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


def _player_surnames(query: str) -> list[str]:
    name_tokens = [
        token
        for token in _CAPITALIZED_WORD.findall(query)
        if token.casefold() not in _GENERIC_QUERY_WORDS
    ]
    surnames = [
        name_tokens[index + 1] if index + 1 < len(name_tokens) else name_tokens[index]
        for index in range(0, len(name_tokens), 2)
    ]
    return list(dict.fromkeys(surnames))


def _candidate_matches_player(candidate: dict, surnames: list[str]) -> bool:
    if not surnames:
        return True
    searchable_text = (
        f"{candidate.get('title', '')} {candidate.get('imageUrl', '')}"
    ).casefold()
    return any(
        re.search(rf"(?<!\w){re.escape(surname.casefold())}(?!\w)", searchable_text)
        for surname in surnames
    )


def _is_blocked_image_url(url: str) -> bool:
    lowered_url = url.casefold()
    return any(blocked in lowered_url for blocked in BLOCKED_URL_SUBSTRINGS)


def _resolve_candidates(
    candidates: list[dict],
    out_path: Path,
    used_urls: set[str],
    failures: list[str],
) -> tuple[str, tuple[float, float], list[int]] | None:
    downloaded: dict[str, tuple[bytes, int, int] | None] = {}

    for minimum_height in (900, 720):
        for candidate in candidates:
            url = candidate.get("imageUrl", "")
            if not url or url in used_urls or _is_blocked_image_url(url):
                continue
            if url not in downloaded:
                try:
                    response = requests.get(url, headers=HEADERS, timeout=10)
                    response.raise_for_status()
                    with Image.open(io.BytesIO(response.content)) as img:
                        downloaded[url] = (response.content, img.width, img.height)
                except (
                    requests.RequestException,
                    UnidentifiedImageError,
                    OSError,
                    cv2.error,
                ) as error:
                    failures.append(f"{type(error).__name__}: {error}")
                    downloaded[url] = None

            image_data = downloaded[url]
            if image_data is None:
                continue
            content, width, height = image_data
            if width < 600 or height < minimum_height:
                continue

            with Image.open(io.BytesIO(content)) as img:
                _, focus = smart_crop_vertical(img, out_path)
            return url, focus, [width, height]

    return None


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
                dimensions = [img.width, img.height]
                _, focus = smart_crop_vertical(img, out_path, src.name)
            image_paths.append(out_path)
            manifest.append(
                {
                    "scene": idx,
                    "source": f"custom:{src.name}",
                    "query": scene.image_query,
                    "narration": scene.narration,
                    "focus": focus,
                    "dimensions": dimensions,
                }
            )
            continue

        candidate_count = 0
        failures: list[str] = []
        candidates: list[dict] = []
        seen_candidate_urls: set[str] = set()

        for search_query in _image_search_queries(scene.image_query):
            search_results = _serper_image_search(search_query)
            candidate_count += len(search_results)
            for candidate in search_results:
                url = candidate.get("imageUrl", "")
                if url and url not in seen_candidate_urls:
                    candidates.append(candidate)
                    seen_candidate_urls.add(url)

        surnames = _player_surnames(scene.image_query)
        verified_candidates = [
            candidate
            for candidate in candidates
            if _candidate_matches_player(candidate, surnames)
        ]
        unverified_candidates = [
            candidate
            for candidate in candidates
            if surnames and not _candidate_matches_player(candidate, surnames)
        ]

        resolved = _resolve_candidates(
            verified_candidates, out_path, used_urls, failures
        )
        if resolved is None and unverified_candidates:
            resolved = _resolve_candidates(
                unverified_candidates, out_path, used_urls, failures
            )

        if resolved is None:
            failure_details = "; ".join(failures[-3:]) or "no eligible image results"
            raise RuntimeError(
                f"Could not download a clean image for scene {idx} after "
                f"{candidate_count} candidates: {scene.image_query}. "
                f"Last errors: {failure_details}"
            )

        saved_url, saved_focus, dimensions = resolved
        used_urls.add(saved_url)
        image_paths.append(out_path)
        manifest.append(
            {
                "scene": idx,
                "source": saved_url,
                "query": scene.image_query,
                "focus": saved_focus,
                "dimensions": dimensions,
            }
        )

    return image_paths, manifest
