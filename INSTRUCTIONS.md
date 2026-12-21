# Answer Booklet Scanner — Setup & Run Instructions

Desktop app for batch-scanning student answer booklets (16 / 32 / 40 pages) into `<student_id>.pdf` files using barcode checks. Pages are automatically oriented (90°/180°/270°) and deskewed so barcodes decode reliably. Scanning stops automatically if a page is missing, out of order, double-fed, or unreadable, and saves incomplete stacks in an error folder.

---

## Automatic Folders (created on first launch)

On startup, if folders aren't already configured, the app creates and selects these inside your **Documents** folder (`%USERPROFILE%\Documents` on Windows, including OneDrive-redirected Documents):

- `Documents\AnswerBookletScanner\ScanInput` — watch-folder input (used in **Watch folder** mode)
- `Documents\AnswerBookletScanner\ScannedPDFs` — finished `<student_id>.pdf` files
- `Documents\AnswerBookletScanner\Errors` — incomplete / error stacks

Sample calibration scans save to `Documents\AnswerBookletScanner\sample_page.png`. You can change any folder at any time using the `...` buttons.

---

## 1. Running on macOS (Ricoh fi-8170 via USB / SANE)

### Prerequisites
- macOS with Homebrew
- Scanner connected over USB and powered on

### One-time setup
```bash
brew install sane-backends
cd "/Users/piyushagarwal/Downloads/Scanner App"
python3 -m venv .venv
.venv/bin/python -m pip install --upgrade pip
.venv/bin/pip install -r requirements.txt
```

> If `python3` lacks `tkinter`, use `/usr/local/bin/python3` (python.org installer) or install `python-tk` via Homebrew.

### Verify scanner detection
```bash
scanimage -L
```

### Run the app
```bash
cd "/Users/piyushagarwal/Downloads/Scanner App"
.venv/bin/python scanner_app.py
```

---

## 2. Running on Windows (from source)

### Prerequisites
- **64-bit Windows 10 or 11**
- **64-bit Python 3.12+** (check **"Add python.exe to PATH"** during install)
- Your scanner's TWAIN driver installed (both **32-bit** and **64-bit** TWAIN drivers are supported; for 32-bit TWAIN from source, also install 32-bit Python via `winget install --id Python.Python.3.12 --architecture x86 -e` and run `py -3.12-32 -m pip install pytwain`)

### Setup & run
```bat
python -m venv .venv-win
.venv-win\Scripts\python.exe -m pip install --upgrade pip
.venv-win\Scripts\python.exe -m pip install -r requirements.txt
.venv-win\Scripts\python.exe scanner_app.py
```

---

## 3. Building the Windows `.exe` & Setup Installer

> **Important:** PyInstaller **cannot cross-compile** a Windows `.exe` from macOS. Build on Windows directly (Option A) or via GitHub Actions on a `windows-latest` runner (Option B).

### Option A — Build in the cloud via GitHub Actions (recommended)
This repository includes [.github/workflows/build-windows.yml](.github/workflows/build-windows.yml):
1. Push your commits to GitHub.
2. Open the repository's **Actions** tab → **Build Windows EXE** → **Run workflow** (or push a tag like `v1.0.0`).
3. Download the **`AnswerBookletScanner-Windows-Setup`** artifact (`AnswerBookletScanner-Setup.exe`).

### Option B — Build locally on Windows
1. *(Optional, for the `Setup.exe` wizard)* Install **Inno Setup 6** from https://jrsoftware.org/isinfo.php.
2. Run:
   ```bat
   build_windows.bat
   ```
3. Outputs:
   - **Portable app:** `dist\AnswerBookletScanner\AnswerBookletScanner.exe`
   - **Windows installer:** `windows\output\AnswerBookletScanner-Setup.exe`

> Windows SmartScreen may warn on unsigned executables ("Windows protected your PC"). Click **More info → Run anyway**.

---

## 4. Scanner Compatibility & First-Time Calibration

Install your scanner's own Windows TWAIN driver before running the app:
- **Both 32-bit and 64-bit TWAIN drivers work directly** in **TWAIN** mode (the Windows build bundles `windows\twain_bridge_x86.exe` to support 32-bit drivers such as Ricoh/Fujitsu **PaperStream IP (TWAIN)** in `C:\Windows\twain_32\Fjicube\`).
- **Any vendor utility** (PaperStream Capture, Epson Scan, Canon CaptureOnTouch, etc.) also works via **Watch folder** mode — point **Scanner saves to** at the folder where that utility drops images.

### First-time setup workflow
1. **Launch the app** — folders in `Documents\AnswerBookletScanner\` are created and selected automatically.
2. **Choose scanner mode:**
   - **Windows:** `TWAIN` (click **Detect** and pick your scanner, e.g. `PaperStream IP fi-8170 [32-bit]`).
   - **macOS:** `SANE (USB)` (auto-detects USB scanners).
   - **Fallback:** `Watch folder`.
3. **Set job & options:**
   - **Pages per booklet:** `16`, `32`, or `40`.
   - **Size / Mode / DPI:** e.g. `A4`, `Color`, `200` DPI (use `300` DPI for small barcodes).
   - **Duplex**, **Auto-orient (rotate)**, and **Deskew** are on by default.
4. **Calibrate barcode areas (once per booklet template):**
   - Load 1 booklet's first page and click **Scan 1 sample page (for setup)**.
   - Drag the **red** box over the student barcode and the **blue** box over the page-number barcode, then click **Save areas**.
   - Uncheck **Verify page numbers (1,2,3...)** if your sheets don't have page-number barcodes.
   - Use **Test decode on an image...** to confirm both barcodes decode cleanly (shows detected `rot=...°`).
5. **Scan:** Load your stack and click **START SCAN**. Settings are saved automatically to `~/.booklet_scanner.json` (`%USERPROFILE%\.booklet_scanner.json` on Windows).

---

## 5. Troubleshooting

- **Scanner not listed in TWAIN mode (Windows):** Confirm the scanner is powered on, connected over USB, and its vendor TWAIN driver is installed, then click **Detect**.
- **`scanimage` not found (macOS):** Run `brew install sane-backends` and check `scanimage -L`.
- **Barcode not detected:** Try **300 DPI**, leave **Auto-orient** and **Deskew** enabled, widen the barcode box to include a white quiet zone, and verify with **Test decode on an image...**.
- **Duplicate student barcode:** Saved safely as `<student_id>_dup1.pdf` with a warning in the log.
