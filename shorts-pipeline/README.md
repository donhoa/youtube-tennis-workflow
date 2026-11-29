# Tennis Shorts Automation Pipeline (v2)

Unzip this archive into the root of your existing private GitHub repository so that:
- `.github/workflows/render-short.yml` lives at the repo root
- `shorts-pipeline/` sits alongside your other project folders

## Upgrades Included
- **Ground-truth script captions:** Whisper is primed with your script and aligned back to your exact script text (no misspelled player names or split hyphenated words).
- **Active-word yellow highlight:** Each 3-word caption chunk highlights the currently spoken word in yellow.
- **Subject-aware 9:16 cropping:** OpenCV face detection + visual saliency fallback centers the crop on the player rather than blindly cropping the middle.
- **Faster cuts & Ken Burns motion:** Targets ~3-second visual beats with subtle slow zoom motion and smooth crossfades.
- **GitHub Artifacts output:** Saves the finished MP4 and manifest to GitHub Actions Artifacts (zero Drive storage quota required).

## Required GitHub Repository Secrets
Add these under **Settings -> Secrets and variables -> Actions**:
- `GEMINI_API_KEY` — Gemini API key from Google AI Studio
- `SERPER_API_KEY` — Image Search API key from serper.dev
- `DRIVE_ROOT_FOLDER_ID` — Folder ID of `Smash Talk Tennis/Shorts Pipeline`
- `GOOGLE_SERVICE_ACCOUNT_JSON` — Full JSON contents of your Google Drive Service Account key

## Local Testing

Use `//` in a script to define manual narration beats. For one-to-one custom photos,
put exactly one `.txt` script and the numbered `.jpg`, `.jpeg`, `.png`, or `.webp`
images in a folder; include one photo per non-empty `//` segment. Images are matched
in natural numeric order (`1.jpg`, `2.jpg`, `10.jpg`). The same folder layout works
in Google Drive.

```text
Intro. // McEnroe, // Federer, // Nadal, // Outro.
```

```bash
cd shorts-pipeline
pip install -r requirements.txt
export GEMINI_API_KEY="your-gemini-key"
export SERPER_API_KEY="your-serper-key"
python main.py --local sample_script.txt
python main.py --local path/to/script-and-images/
```
