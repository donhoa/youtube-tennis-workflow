import os
from google.auth import default
from googleapiclient.discovery import build

SCOPES = ["https://www.googleapis.com/auth/drive.readonly"]
FOLDER_MIME = "application/vnd.google-apps.folder"


def main():
    creds, _ = default(scopes=SCOPES)
    service = build("drive", "v3", credentials=creds, cache_discovery=False)
    root_id = os.environ["DRIVE_ROOT_FOLDER_ID"]

    # Find 01_Inbox inside Shorts Pipeline
    q_folder = (
        f"name='01_Inbox' and '{root_id}' in parents "
        f"and mimeType='{FOLDER_MIME}' and trashed=false"
    )
    folders = service.files().list(q=q_folder, fields="files(id)").execute().get("files", [])
    if not folders:
        print("false")
        return

    inbox_id = folders[0]["id"]
    q_items = f"'{inbox_id}' in parents and trashed=false"
    items = service.files().list(q=q_items, pageSize=1, fields="files(id)").execute().get("files", [])
    print("true" if items else "false")


if __name__ == "__main__":
    main()
