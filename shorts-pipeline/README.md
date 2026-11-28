# Tennis Shorts Automation Pipeline

Unzip this archive into the root of your existing private GitHub repository so that:
- `.github/workflows/render-short.yml` lives at the repo root
- `shorts-pipeline/` sits alongside your other project folders

## Required GitHub Repository Secrets
Add these under **Settings -> Secrets and variables -> Actions**:
- `GEMINI_API_KEY` — Gemini API key from Google AI Studio
- `SERPER_API_KEY` — Image Search API key from serper.dev
- `DRIVE_ROOT_FOLDER_ID` — Folder ID of `Smash Talk Tennis/Shorts Pipeline`
- `GOOGLE_SERVICE_ACCOUNT_JSON` — Full JSON contents of your Google Drive Service Account key

## Local Testing
```bash
cd shorts-pipeline
pip install -r requirements.txt
export GEMINI_API_KEY="your-gemini-key"
export SERPER_API_KEY="your-serper-key"
python main.py --local sample_script.txt
```
