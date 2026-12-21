# Answer Booklet Scanner — Setup & Run Instructions

Desktop app for batch-scanning student answer booklets (16 / 32 / 40 pages) into `<student_id>.pdf` files using barcode checks. It stops automatically if a page is missing, out of order, double-fed, or unreadable, and saves incomplete stacks in an error folder.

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
Expected output for the Ricoh fi-8170:
```text
device `fujitsu:fi-8170:1843284' is a FUJITSU fi-8170 scanner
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
- Scanner drivers installed (see [Section 4: Scanner Drivers](#4-scanner-drivers-ricoh-fi-8170--common-brands))

### Setup & run
Open **PowerShell** or **Command Prompt** in this project folder:

```bat
python -m venv .venv-win
.venv-win\Scripts\python.exe -m pip install --upgrade pip
.venv-win\Scripts\python.exe -m pip install -r requirements.txt
.venv-win\Scripts\python.exe scanner_app.py
```

---

## 3. Building the Windows `.exe` & Setup Installer

> **Important:** PyInstaller **cannot cross-compile** a Windows `.exe` from macOS. Build on Windows directly (Option A) or via GitHub Actions on a `windows-latest` runner (Option B).

### Option A — Build locally on Windows (recommended if you want offline drivers bundled)
1. *(Optional, for offline driver bundling)* Place vendor driver installers (`.msi`, `.exe`, or extracted `.inf` folders) into `windows\drivers\`. See [windows/drivers/README.txt](windows/drivers/README.txt).
2. *(Optional, for the `Setup.exe` wizard)* Install **Inno Setup 6** from https://jrsoftware.org/isinfo.php.
3. Double-click or run:
   ```bat
   build_windows.bat
   ```
4. Outputs:
   - **Portable app:** `dist\AnswerBookletScanner\AnswerBookletScanner.exe` (keep the whole `dist\AnswerBookletScanner\` folder together)
   - **Windows installer** (when Inno Setup 6 is installed): `windows\output\AnswerBookletScanner-Setup.exe`

### Option B — Build in the cloud via GitHub Actions (no Windows PC needed)
This repository includes [.github/workflows/build-windows.yml](.github/workflows/build-windows.yml):
1. Push your commits to GitHub.
2. Open the repository's **Actions** tab → **Build Windows EXE** → **Run workflow** (or push a tag like `v1.0.0`).
3. Download the build artifacts when finished:
   - `AnswerBookletScanner-Windows-Portable` (`.exe` + runtime folder)
   - `AnswerBookletScanner-Windows-Setup` (`AnswerBookletScanner-Setup.exe`)

> Windows SmartScreen may warn on unsigned executables ("Windows protected your PC"). Click **More info → Run anyway** (or sign the `.exe` with a code-signing certificate for wide distribution).

---

## 4. Scanner Drivers (Ricoh fi-8170 & Common Brands)

Because proprietary scanner drivers (like Ricoh PaperStream IP) are vendor-licensed and cannot be redistributed inside a public build, the installer includes **`windows\setup_drivers.ps1`** (also available from the Start Menu and the **Check / Install Scanner Drivers...** button inside the app on Windows). It:
- Checks 64-bit vs 32-bit `twaindsm.dll` and installed TWAIN drivers (`.ds`).
- Detects connected USB scanners by vendor/product ID (including **Ricoh fi-8170 `VID_04C5&PID_15FF`**).
- Silently installs any `.inf` (`pnputil`) or `.msi` (`msiexec /qn`) drivers placed in `windows\drivers\`, and launches any `.exe` vendor installers.
- Lists / opens official vendor download pages when a driver is missing.
- Optionally runs `pnputil /scan-devices` for Windows PnP/WIA drivers and offers to install **NAPS2** (`winget install --id Cyanfish.NAPS2 -e`) as a universal WIA / eSCL / 32-bit+64-bit TWAIN companion.

### Ricoh / Fujitsu fi-8170 (32-bit & 64-bit TWAIN)
- The Windows build now includes a bundled **32-bit TWAIN bridge** (`windows\twain_bridge_x86.exe`), so **both** driver types work directly in **TWAIN** mode:
  - **PaperStream IP (TWAIN)** (32-bit, installs into `C:\Windows\twain_32\Fjicube\`) — works automatically via the bundled 32-bit bridge.
  - **PaperStream IP (TWAIN x64)** (64-bit, installs into `C:\Windows\twain_64\`) — works natively.
- Open the app, choose **TWAIN** mode, and click **Detect** to pick your scanner (e.g. `PaperStream IP fi-8170 [32-bit]`).
- If no driver is installed yet, download from PFU/Ricoh: https://www.pfu.ricoh.com/global/scanners/fisp/dl/  
  *(Select **fi-8000 Series → fi-8170 → Windows → PaperStream IP (TWAIN x64)** or standard **PaperStream IP (TWAIN)**.)*
- If 64-bit `twaindsm.dll` is missing in `C:\Windows\System32\`, download from https://github.com/twain/twain-dsm/releases.
- **Watch folder alternative:** Use **PaperStream Capture** or **NAPS2** to save scanned images into a folder, and choose **Watch folder** mode in this app.

### Official drivers for other common scanner brands
| Brand | USB VID | Official Download Portal | Notes |
| --- | --- | --- | --- |
| Ricoh / Fujitsu fi & SP | `04C5` | https://www.pfu.ricoh.com/global/scanners/fisp/dl/ | Choose **PaperStream IP (TWAIN x64)** for direct mode |
| Ricoh (MFPs/scanners) | `05CA` | https://support.ricoh.com/ | Download 64-bit TWAIN driver |
| Epson | `04B8` | https://support.epson.com/ | Epson Scan 2 / TWAIN driver |
| Canon / imageFORMULA | `04A9`, `1083` | https://www.usa.canon.com/support | Canon TWAIN / CaptureOnTouch |
| Brother | `04F9` | https://support.brother.com/ | Full Driver & Software Package |
| HP | `03F0` | https://support.hp.com/drivers | HP Universal Scan / Full Software |
| Kodak Alaris | `040A` | https://www.kodakalaris.com/en-us/b2b/support | Kodak Alaris TWAIN driver |
| Avision | `0638` | https://www.avision.com/ | Avision TWAIN driver |
| Panasonic | `04DA` | https://panasonic.net/cns/scanner/ | Image Capture / TWAIN driver |

> For scanners that only provide **WIA**, **eSCL (network)**, or **32-bit-only TWAIN** drivers on Windows, use **NAPS2** (or the vendor's scan utility) to save pages to a folder and run this app in **Watch folder** mode.

### Creating a fully offline multi-scanner installer (for IT teams)
1. Download the official drivers you want to ship (for PaperStream IP silent MSI installs, launch the Ricoh `.exe` until the first prompt, copy the extracted `.msi` + `.cab` files from `%TEMP%`, or extract the `.inf` package).
2. Drop them into `windows\drivers\`.
3. Run `build_windows.bat` on Windows with Inno Setup 6 installed.
4. Distribute `windows\output\AnswerBookletScanner-Setup.exe` — note `.gitignore` excludes `windows/drivers/*` so proprietary installers are never accidentally committed to git.

---

## 5. First-Time Calibration & Daily Scanning

1. **Load answer sheets** into the ADF (check **Duplex** if scanning both sides of each sheet).
2. **Choose scanner mode:**
   - **macOS:** `SANE (USB)` (auto-detects `fujitsu:fi-8170:...`).
   - **Windows (direct):** `TWAIN` (requires matching 64-bit TWAIN driver + `twaindsm.dll`).
   - **Any OS / any scanner app:** `Watch folder` (point **Scanner saves to** at the folder where PaperStream Capture / NAPS2 / Epson Scan drops images).
3. **Set folders & booklet count:**
   - **Pages per booklet:** `16`, `32`, or `40`.
   - **Save PDFs to:** folder for finished `<student_id>.pdf` files.
   - **Error / partial to:** folder for incomplete or mismatched stacks.
   - **Size / Mode / DPI:** e.g. `A4`, `Color`, `200` DPI (use `300` DPI if small barcodes fail to decode).
4. **Calibrate barcode areas (once per booklet template):**
   - On macOS, click **Scan 1 sample page (for setup)** (or pick an existing scan with **Set barcode areas...**).
   - Drag the **red** box over the student barcode and the **blue** box over the page-number barcode, then click **Save areas**.
   - If your sheets do not have page-number barcodes, uncheck **Verify page numbers (1,2,3...)**.
   - Click **Test decode on an image...** to confirm both barcodes decode cleanly.
5. **Start scanning:** Click **START SCAN**. Settings are saved automatically to `~/.booklet_scanner.json` (`%USERPROFILE%\.booklet_scanner.json` on Windows).

---

## 6. Troubleshooting

- **`scanimage` not found (macOS):** Run `brew install sane-backends` and verify `/opt/homebrew/bin/scanimage` exists.
- **No USB scanner detected (macOS):** Check USB cable and power, then run `scanimage -L` and `sane-find-scanner`.
- **`Could not load twaindsm.dll for 64-bit Python` (Windows):** Install 64-bit `twaindsm.dll` into `C:\Windows\System32\` from https://github.com/twain/twain-dsm/releases, or run `windows\setup_drivers.ps1`.
- **fi-8170 doesn't appear in TWAIN mode (Windows):** Make sure **PaperStream IP (TWAIN x64)** is installed — not the 32-bit *PaperStream IP (TWAIN)* driver. Check `C:\Windows\twain_64\`.
- **Barcode not detected:** Try **300 DPI**, ensure **Deskew** is on, widen the ROI slightly to include white quiet zone around the barcode, and test with **Test decode on an image...**.
- **Duplicate student barcode:** Saved safely as `<student_id>_dup1.pdf` with a warning in the log.
