import io
import re
from pathlib import Path
from google.auth import default
from googleapiclient.discovery import build
from googleapiclient.http import MediaIoBaseDownload

SCOPES = ["https://www.googleapis.com/auth/drive"]
FOLDER_MIME = "application/vnd.google-apps.folder"
DOC_MIME = "application/vnd.google-apps.document"
IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}


def _natural_sort_key(name: str) -> tuple[tuple[int, int | str], ...]:
    return tuple(
        (0, int(part)) if part.isdigit() else (1, part.lower())
        for part in re.split(r"(\d+)", name)
    )


class DrivePipelineClient:
    def __init__(self, root_folder_id: str):
        creds, _ = default(scopes=SCOPES)
        self.service = build("drive", "v3", credentials=creds, cache_discovery=False)
        self.root_id = root_folder_id
        self.folders = {
            name: self._get_folder_id(name, root_folder_id)
            for name in ["01_Inbox", "02_Done"]
        }
        photo_bank_id = self._find_folder_id("00_Photo_Bank", root_folder_id)
        if photo_bank_id:
            self.folders["00_Photo_Bank"] = photo_bank_id

    def _find_folder_id(self, name: str, parent_id: str) -> str | None:
        q = (
            f"name='{name}' and '{parent_id}' in parents "
            f"and mimeType='{FOLDER_MIME}' and trashed=false"
        )
        res = self.service.files().list(q=q, fields="files(id)").execute()
        return res["files"][0]["id"] if res["files"] else None

    def _get_folder_id(self, name: str, parent_id: str) -> str:
        folder_id = self._find_folder_id(name, parent_id)
        if folder_id:
            return folder_id
        raise RuntimeError(f"Expected subfolder '{name}' inside Drive root folder '{parent_id}'.")

    def move_item(self, file_id: str, from_folder: str, to_folder: str):
        self.service.files().update(
            fileId=file_id,
            addParents=self.folders[to_folder],
            removeParents=self.folders[from_folder],
            fields="id, parents",
        ).execute()

    def get_next_inbox_item(self) -> dict | None:
        q = f"'{self.folders['01_Inbox']}' in parents and trashed=false"
        res = (
            self.service.files()
            .list(q=q, orderBy="createdTime asc", pageSize=1, fields="files(id, name, mimeType)")
            .execute()
        )
        if not res["files"]:
            return None
        return res["files"][0]

    def _download_text(self, file_id: str, mime_type: str) -> str:
        buf = io.BytesIO()
        if mime_type == DOC_MIME:
            req = self.service.files().export_media(fileId=file_id, mimeType="text/plain")
        else:
            req = self.service.files().get_media(fileId=file_id)
        downloader = MediaIoBaseDownload(buf, req)
        done = False
        while not done:
            _, done = downloader.next_chunk()
        return buf.getvalue().decode("utf-8-sig").strip()

    def _download_binary(self, file_id: str, dest: Path):
        with open(dest, "wb") as f:
            req = self.service.files().get_media(fileId=file_id)
            downloader = MediaIoBaseDownload(f, req)
            done = False
            while not done:
                _, done = downloader.next_chunk()

    def load_job_inputs(self, item: dict, work_dir: Path) -> tuple[str, list[Path]]:
        """Returns (script_text, list_of_optional_custom_image_paths)."""
        custom_images: list[Path] = []
        if item["mimeType"] != FOLDER_MIME:
            return self._download_text(item["id"], item["mimeType"]), custom_images

        q = f"'{item['id']}' in parents and trashed=false"
        children = (
            self.service.files()
            .list(q=q, orderBy="name asc", fields="files(id, name, mimeType)")
            .execute()
            .get("files", [])
        )
        script_text = ""
        custom_dir = work_dir / "custom_images"
        custom_dir.mkdir(parents=True, exist_ok=True)
        image_children = []

        for child in children:
            name = child["name"]
            if name.startswith("."):
                continue
            extension = Path(name).suffix.lower()
            if child["mimeType"] == DOC_MIME or extension == ".txt":
                script_text = self._download_text(child["id"], child["mimeType"])
            elif child["mimeType"].startswith("image/") or extension in IMAGE_EXTENSIONS:
                image_children.append(child)

        for child in sorted(image_children, key=lambda image: _natural_sort_key(image["name"])):
            out = custom_dir / child["name"]
            self._download_binary(child["id"], out)
            custom_images.append(out)

        if not script_text:
            raise ValueError(f"No Google Doc or .txt script found inside folder '{item['name']}'")
        return script_text, custom_images
