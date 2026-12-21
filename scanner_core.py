"""
scanner_core.py - logic for batch-scanning answer booklets (no GUI).

Flow: pages arrive one by one -> BookletBatcher.feed(img)
  * first page of a booklet must carry the student barcode (fixed area)
  * next pages are counted up to `pages_per_booklet`
  * student barcode too early  -> ScanError (pages missing)
  * no student barcode after N -> ScanError (extra page / unreadable barcode)
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field, asdict, fields
from pathlib import Path

import cv2
import numpy as np
import zxingcpp
import img2pdf

FORMATS = ["Any", "QRCode", "Code128", "Code39", "Code93", "Codabar",
           "EAN13", "EAN8", "ITF", "DataMatrix", "PDF417"]
IMAGE_EXTS = (".jpg", ".jpeg", ".png", ".tif", ".tiff", ".bmp",
              ".pnm", ".ppm", ".pgm", ".pbm")
SANE_MODES = ["Color", "Gray", "Lineart"]
DPI_OPTIONS = [150, 200, 300, 400, 600]
PAGE_SIZES = {
    "A4": (210.0, 297.0, False),
    "Letter": (215.872, 279.364, False),
    "Legal": (215.872, 355.6, False),
    "Auto": (215.872, 360.0, True),
}


def find_scanimage():
    """Return path to SANE's scanimage binary, including Homebrew locations."""
    found = shutil.which("scanimage")
    if found:
        return found
    for candidate in ("/opt/homebrew/bin/scanimage", "/usr/local/bin/scanimage"):
        if Path(candidate).is_file() and os.access(candidate, os.X_OK):
            return candidate
    return None


def default_documents_dir():
    """Return the user's Documents folder (handles Windows OneDrive redirection)."""
    if sys.platform == "win32":
        try:
            import ctypes as ct

            class GUID(ct.Structure):
                _fields_ = [
                    ("Data1", ct.c_uint32),
                    ("Data2", ct.c_uint16),
                    ("Data3", ct.c_uint16),
                    ("Data4", ct.c_ubyte * 8),
                ]

            folder_id = GUID(
                0xFDD39AD0, 0x238F, 0x46AF,
                (ct.c_ubyte * 8)(0xAD, 0x4F, 0x6C, 0x99, 0x00, 0xF5, 0x65, 0x54),
            )
            path_ptr = ct.c_wchar_p()
            hr = ct.windll.shell32.SHGetKnownFolderPath(
                ct.byref(folder_id), 0, None, ct.byref(path_ptr)
            )
            if hr == 0 and path_ptr.value:
                try:
                    return Path(path_ptr.value)
                finally:
                    ct.windll.ole32.CoTaskMemFree(path_ptr)
        except Exception:
            pass
    return Path.home() / "Documents"


def default_app_dirs():
    """Default working folders under <Documents>/AnswerBookletScanner."""
    base = default_documents_dir() / "AnswerBookletScanner"
    return {
        "watch_dir": str(base / "ScanInput"),
        "out_dir": str(base / "ScannedPDFs"),
        "error_dir": str(base / "Errors"),
    }


def ensure_default_dirs(s):
    """Fill blank folder settings with Documents defaults and create them."""
    defaults = default_app_dirs()
    for key, val in defaults.items():
        if not (getattr(s, key, "") or "").strip():
            setattr(s, key, val)
        p = Path(getattr(s, key))
        try:
            p.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
    return s


def default_source():
    if sys.platform == "win32":
        return "twain"
    return "sane" if find_scanimage() else "folder"


def find_twain_bridge():
    """Return path to the bundled 32-bit twain_bridge_x86.exe helper on Windows."""
    candidates = [
        Path(sys.executable).resolve().parent / "windows" / "twain_bridge_x86.exe",
        Path(__file__).resolve().parent / "windows" / "twain_bridge_x86.exe",
    ]
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.insert(1, Path(meipass) / "windows" / "twain_bridge_x86.exe")
    for p in candidates:
        if p.is_file():
            return str(p)
    return None


def _twain_bridge_cmd():
    """Return argv prefix to run the 32-bit TWAIN bridge (EXE or `py -3-32` from source)."""
    exe = find_twain_bridge()
    if exe:
        return [exe]
    if sys.platform != "win32":
        return None
    bridge_py = Path(__file__).resolve().parent / "windows" / "twain_bridge_x86.py"
    if not bridge_py.is_file():
        return None
    import struct
    if struct.calcsize("P") * 8 == 32:
        return [sys.executable, str(bridge_py)]
    py_launcher = shutil.which("py")
    if py_launcher:
        try:
            chk = subprocess.run(
                [py_launcher, "-3-32", "-c", "import twain"],
                capture_output=True, text=True, timeout=5, check=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            if chk.returncode == 0:
                return [py_launcher, "-3-32", str(bridge_py)]
        except Exception:
            pass
    return None


def list_sane_devices(timeout=15):
    """Return list of (device_id, description) tuples reported by scanimage."""
    scanimage = find_scanimage()
    if not scanimage:
        return []
    try:
        res = subprocess.run(
            [scanimage, "-f", "%d\t%v %m%n"],
            capture_output=True, text=True, timeout=timeout, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    devices = []
    for line in res.stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        if "\t" in line:
            dev_id, desc = line.split("\t", 1)
            devices.append((dev_id.strip(), desc.strip()))
        else:
            devices.append((line, line))
    devices.sort(key=lambda item: (0 if "fi-8170" in item[0].lower() else 1, item[0]))
    return devices


class ScanError(Exception):
    """Raised when scanning must stop."""


# ------------------------------------------------------------------ settings
@dataclass
class Settings:
    pages_per_booklet: int = 16                  # 16 / 32 / 40
    source: str = field(default_factory=default_source)  # "sane", "folder", or "twain"
    watch_dir: str = ""
    out_dir: str = ""
    error_dir: str = ""
    # SANE direct scanner options (macOS/Linux USB scanners such as Ricoh fi-8170)
    sane_device: str = ""
    twain_device: str = ""
    sane_duplex: bool = True
    sane_mode: str = "Color"
    page_size: str = "A4"
    double_feed_stop: bool = True
    deskew: bool = True
    auto_orient: bool = True
    # areas are fractions of the page: [x, y, width, height]
    student_roi: list = field(default_factory=lambda: [0.10, 0.05, 0.50, 0.12])
    pageno_roi: list = field(default_factory=lambda: [0.70, 0.00, 0.30, 0.08])
    student_format: str = "Any"
    pageno_format: str = "Any"
    student_remove_regex: str = r"[^A-Za-z0-9]"  # characters removed from the file name
    student_min_len: int = 4
    pageno_regex: str = r"\d+"
    check_page_numbers: bool = True
    strict_pageno: bool = False                  # stop if page-no barcode unreadable
    dpi: int = 200
    jpeg_quality: int = 75

    @staticmethod
    def load(path):
        s = Settings()
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
            names = {f.name for f in fields(Settings)}
            for k, v in data.items():
                if k in names:
                    setattr(s, k, v)
        except (OSError, ValueError):
            pass
        return s

    def save(self, path):
        Path(path).write_text(json.dumps(asdict(self), indent=2), encoding="utf-8")


# ------------------------------------------------------------------ barcode reading
def _fmt(name):
    return None if name in (None, "", "Any") else getattr(zxingcpp.BarcodeFormat, name)


def read_all(img, fmt="Any"):
    """All barcodes zxing finds in an image (list of Barcode objects)."""
    f = _fmt(fmt)
    return zxingcpp.read_barcodes(img, formats=f) if f is not None else zxingcpp.read_barcodes(img)


def crop_roi(img, roi):
    h, w = img.shape[:2]
    x, y, rw, rh = roi
    x0, y0 = max(0, int(x * w)), max(0, int(y * h))
    x1, y1 = min(w, int((x + rw) * w)), min(h, int((y + rh) * h))
    return img[y0:y1, x0:x1]


def read_roi(img, roi, fmt="Any"):
    """Decode the barcode inside an area. Returns text or None."""
    region = crop_roi(img, roi)
    if region.size == 0:
        return None
    gray = cv2.cvtColor(region, cv2.COLOR_BGR2GRAY) if region.ndim == 3 else region
    gray = cv2.copyMakeBorder(gray, 20, 20, 20, 20, cv2.BORDER_CONSTANT, value=255)  # quiet zone
    variants = [
        gray,
        cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)[1],
        cv2.resize(gray, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC),
        cv2.adaptiveThreshold(gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
                              cv2.THRESH_BINARY, 31, 10),
    ]
    for v in variants:
        res = read_all(v, fmt)
        if res:
            return res[0].text.strip()
    return None


def clean_student(raw, s: Settings):
    if not raw:
        return None
    try:
        out = re.sub(s.student_remove_regex, "", raw) if s.student_remove_regex else raw
    except re.error:
        out = raw
    return out if len(out) >= s.student_min_len else None


def parse_pageno(raw, s: Settings):
    if not raw:
        return None
    try:
        m = re.search(s.pageno_regex, raw)
        if not m:
            return None
        return int(m.group(1) if m.groups() else m.group(0))
    except (re.error, ValueError):
        return None


# ------------------------------------------------------------------ files
def imread_any(path):
    """cv2.imread that also works with non-ASCII Windows paths."""
    data = np.fromfile(str(path), dtype=np.uint8)
    return cv2.imdecode(data, cv2.IMREAD_COLOR)


def write_pdf(imgs, path, s: Settings):
    blobs = []
    for im in imgs:
        ok, buf = cv2.imencode(".jpg", im, [cv2.IMWRITE_JPEG_QUALITY, s.jpeg_quality])
        if ok:
            blobs.append(buf.tobytes())
    layout = img2pdf.get_fixed_dpi_layout_fun((s.dpi, s.dpi))
    Path(path).write_bytes(img2pdf.convert(blobs, layout_fun=layout))


def safe_name(txt):
    return re.sub(r'[\\/:*?"<>|\s]+', "_", txt) or "unknown"


# ------------------------------------------------------------------ orientation & deskew
_CV_ROTATE = {
    90: cv2.ROTATE_90_CLOCKWISE,
    180: cv2.ROTATE_180,
    270: cv2.ROTATE_90_COUNTERCLOCKWISE,
}


def rotate_cw(img, deg):
    """Rotate image clockwise by 0, 90, 180, or 270 degrees."""
    code = _CV_ROTATE.get(int(deg) % 360)
    return img if code is None else cv2.rotate(img, code)


def barcode_rotation(b):
    """Return barcode rotation in degrees (compatible across zxing-cpp versions)."""
    return int(getattr(b, "rotation", getattr(b, "orientation", 0)) or 0)


def _cardinal_fix_cw(b):
    """Clockwise angle (0/90/180/270) needed to bring barcode b upright."""
    snapped = (round(barcode_rotation(b) / 90.0) * 90) % 360
    return (-snapped) % 360


def deskew_page(img, max_angle=15.0, min_angle=0.7):
    """
    Straighten a slightly tilted scanned page (works on TWAIN, Watch folder, and SANE).
    Leaves already-straight pages untouched. Returns (image, applied_angle_degrees).
    """
    h, w = img.shape[:2]
    if min(h, w) < 100:
        return img, 0.0
    scale = min(1.0, 1000.0 / max(h, w))
    small = cv2.resize(img, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA) if scale < 1.0 else img
    gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY) if small.ndim == 3 else small
    _, bw = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    bh, bw_w = bw.shape[:2]
    my, mx = max(2, int(bh * 0.03)), max(2, int(bw_w * 0.03))
    inner = bw[my:bh - my, mx:bw_w - mx]
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (15, 1))
    merged = cv2.dilate(inner, kernel, iterations=1)
    # Canny collapses thick dilated blocks (e.g. barcodes) to their outer edges,
    # avoiding spurious diagonal chords inside solid rectangles.
    edges = cv2.Canny(merged, 50, 150)
    lines = cv2.HoughLinesP(
        edges, 1, np.pi / 720, threshold=80,
        minLineLength=max(40, int(inner.shape[1] * 0.15)),
        maxLineGap=20,
    )
    if lines is None or len(lines) < 3:
        return img, 0.0
    angles = []
    for x1, y1, x2, y2 in np.asarray(lines).reshape(-1, 4):
        dx, dy = x2 - x1, y2 - y1
        if dx == 0:
            continue
        ang = float(np.degrees(np.arctan2(dy, dx)))
        if ang > 90:
            ang -= 180
        elif ang < -90:
            ang += 180
        if abs(ang) <= max_angle:
            angles.append(ang)
    if len(angles) < 3:
        return img, 0.0
    med = float(np.median(angles))
    mad = float(np.median([abs(a - med) for a in angles]))
    if mad > 1.5 or abs(med) < min_angle or abs(med) > max_angle:
        return img, 0.0
    M = cv2.getRotationMatrix2D((w / 2.0, h / 2.0), med, 1.0)
    rotated = cv2.warpAffine(
        img, M, (w, h),
        flags=cv2.INTER_CUBIC,
        borderMode=cv2.BORDER_CONSTANT,
        borderValue=(255, 255, 255),
    )
    return rotated, med


def _hint_rotations(img, fmt="Any"):
    """Suggest likely upright CW rotations (90/180/270) from barcodes anywhere on the page."""
    h, w = img.shape[:2]
    scale = min(1.0, 1800.0 / max(h, w))
    probe = cv2.resize(img, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA) if scale < 1.0 else img
    hints = []
    try:
        found = read_all(probe, fmt)
    except Exception:
        found = []
    for b in found:
        fix = _cardinal_fix_cw(b)
        if fix in (90, 180, 270) and fix not in hints:
            hints.append(fix)
    for fallback in (180, 90, 270):
        if fallback not in hints:
            hints.append(fallback)
    return hints


# ------------------------------------------------------------------ the state machine
class BookletBatcher:
    def __init__(self, s: Settings):
        self.s = s
        self.student = None
        self.pages = []
        self.booklet_rotation = 0
        self.saved = 0
        self.total_pages = 0
        Path(s.out_dir).mkdir(parents=True, exist_ok=True)
        Path(s.error_dir).mkdir(parents=True, exist_ok=True)

    @property
    def count(self):
        return len(self.pages)

    def _orient_first_page(self, img):
        """Return (oriented_img, raw_student, student, applied_rot_deg)."""
        s = self.s
        raw = read_roi(img, s.student_roi, s.student_format)
        stu = clean_student(raw, s)
        if stu or not s.auto_orient:
            return img, raw, stu, 0

        best = None
        for deg in _hint_rotations(img, s.student_format):
            cand = rotate_cw(img, deg)
            r = read_roi(cand, s.student_roi, s.student_format)
            st = clean_student(r, s)
            if not st:
                continue
            if not s.check_page_numbers:
                return cand, r, st, deg
            rp = read_roi(cand, s.pageno_roi, s.pageno_format)
            pn = parse_pageno(rp, s)
            if pn == 1:
                return cand, r, st, deg
            if best is None:
                best = (cand, r, st, deg)
        return best if best is not None else (img, raw, stu, 0)

    def _orient_inner_page(self, img, expected):
        """Apply booklet orientation and fix individually rotated/flipped inner pages."""
        s = self.s
        if not s.auto_orient:
            raw = read_roi(img, s.student_roi, s.student_format)
            return img, raw, 0

        base_deg = self.booklet_rotation % 360
        cur = rotate_cw(img, base_deg)
        raw_s = read_roi(cur, s.student_roi, s.student_format)
        if raw_s:
            return cur, raw_s, base_deg

        # Fast path: page-number barcode already readable at booklet's orientation
        if s.check_page_numbers:
            rp = read_roi(cur, s.pageno_roi, s.pageno_format)
            if parse_pageno(rp, s) == expected:
                return cur, None, base_deg

        # Fallback: check 180/90/270 relative to booklet orientation for flipped pages
        # or an upside-down early student barcode (missing-page error).
        alt_pageno = None
        for rel in (180, 90, 270):
            cand = rotate_cw(cur, rel)
            rs = read_roi(cand, s.student_roi, s.student_format)
            if clean_student(rs, s):
                return cand, rs, (base_deg + rel) % 360
            if s.check_page_numbers:
                rp = read_roi(cand, s.pageno_roi, s.pageno_format)
                pn = parse_pageno(rp, s)
                if pn == expected:
                    return cand, None, (base_deg + rel) % 360
                if pn is not None and alt_pageno is None:
                    alt_pageno = (cand, None, (base_deg + rel) % 360)
        return alt_pageno if alt_pageno is not None else (cur, None, base_deg)

    def feed(self, img):
        """Process one page. Returns a dict of events; raises ScanError to stop."""
        s = self.s
        self.total_pages += 1
        ev = {"warnings": []}
        if s.deskew:
            img, skew = deskew_page(img)
            if abs(skew) >= 0.7:
                ev["deskewed"] = skew

        if self.student is None:                       # expecting a FIRST page
            img, raw_student, student, rot_deg = self._orient_first_page(img)
            if rot_deg:
                ev["rotated"] = rot_deg
            if not student:
                self._dump_error(img)
                why = (f"found '{raw_student}' but it is invalid"
                       if raw_student else "no barcode found")
                raise ScanError(
                    f"Expected first page of a new booklet, but {why} in the student area. "
                    f"(extra page, page out of order, or unreadable barcode)")
            self.student, self.pages = student, [img]
            self.booklet_rotation = rot_deg
            self._check_pageno(img, 1, ev)
        else:                                          # inside a booklet
            img, raw_student, rot_deg = self._orient_inner_page(img, self.count + 1)
            if rot_deg:
                ev["rotated"] = rot_deg
            if raw_student:                            # barcode arrived too early
                n, cur = self.count, self.student
                self._dump_error(img)
                raise ScanError(
                    f"Student barcode '{raw_student}' arrived after only {n} pages of "
                    f"'{cur}' (expected {s.pages_per_booklet}). Pages are missing.")
            self.pages.append(img)
            self._check_pageno(img, self.count, ev)

        ev["student"], ev["count"] = self.student, self.count
        if self.count == s.pages_per_booklet:
            ev["saved_as"], dup = self._save()
            if dup:
                ev["warnings"].append(f"Duplicate student barcode - saved as {ev['saved_as']}")
        return ev

    def _check_pageno(self, img, expected, ev):
        s = self.s
        if not s.check_page_numbers:
            return
        raw = read_roi(img, s.pageno_roi, s.pageno_format)
        n = parse_pageno(raw, s)
        if n is None:
            msg = f"page {expected}: page-number barcode unreadable"
            if s.strict_pageno:
                cur = self.student
                self._dump_error(None)
                raise ScanError(f"{cur}: {msg}")
            ev["warnings"].append(msg)
        elif n != expected:
            cur = self.student
            self._dump_error(None)
            raise ScanError(f"{cur}: page-number barcode says {n} (raw '{raw}'), "
                            f"expected {expected}. Page missing or out of order.")

    def _save(self):
        base = safe_name(self.student)
        path = Path(self.s.out_dir) / f"{base}.pdf"
        i, dup = 1, False
        while path.exists():
            path, dup = Path(self.s.out_dir) / f"{base}_dup{i}.pdf", True
            i += 1
        write_pdf(self.pages, path, self.s)
        self.saved += 1
        self.student, self.pages, self.booklet_rotation = None, [], 0
        return path.name, dup

    def _dump_error(self, img):
        """Keep everything scanned so far; booklet state is reset."""
        pages = list(self.pages)
        if img is not None:
            pages.append(img)
        if pages:
            tag = safe_name(self.student or "unknown")
            write_pdf(pages, Path(self.s.error_dir) / f"{tag}_{int(time.time())}_INCOMPLETE.pdf", self.s)
        self.student, self.pages, self.booklet_rotation = None, [], 0

    def abort_partial(self):
        """User pressed Stop in the middle of a booklet."""
        n = self.count
        if n:
            self._dump_error(None)
        return n


# ------------------------------------------------------------------ page sources
def folder_pages(watch_dir, stop_event, poll=0.3):
    """Yield (path, image) as the scanner drops files into watch_dir."""
    folder = Path(watch_dir)
    while not stop_event.is_set():
        files = sorted((p for p in folder.iterdir() if p.suffix.lower() in IMAGE_EXTS),
                       key=lambda p: [int(t) if t.isdigit() else t.lower()
                                      for t in re.split(r"(\d+)", p.name)])
        if not files:
            time.sleep(poll)
            continue
        for p in files:
            if stop_event.is_set():
                return
            size = -1
            for _ in range(50):                       # wait until the scanner finished writing
                now = p.stat().st_size
                if now == size and now > 0:
                    break
                size = now
                time.sleep(0.1)
            img = imread_any(p)
            if img is not None:
                yield p, img


def _resolve_sane_device(s: Settings):
    scanimage = find_scanimage()
    if not scanimage:
        raise RuntimeError(
            "SANE (`scanimage`) was not found. On macOS, run `brew install sane-backends`."
        )
    device = (s.sane_device or "").strip()
    if not device:
        devices = list_sane_devices()
        if not devices:
            raise RuntimeError(
                "No SANE scanner detected. Check that the Ricoh fi-8170 is powered on and connected via USB."
            )
        device = devices[0][0]
    return scanimage, device


def build_sane_command(scanimage, device, batch_pattern, s: Settings,
                       duplex=None, batch_count=None):
    """Build the scanimage CLI command for direct ADF scanning."""
    pw, ph, use_ald = PAGE_SIZES.get(s.page_size, PAGE_SIZES["A4"])
    use_duplex = s.sane_duplex if duplex is None else duplex
    mode = s.sane_mode if s.sane_mode in SANE_MODES else "Color"
    cmd = [
        scanimage,
        "-d", device,
        "--source", "ADF Duplex" if use_duplex else "ADF Front",
        "--mode", mode,
        "--resolution", str(int(s.dpi)),
        "--format=pnm",
        f"--batch={batch_pattern}",
        "--batch-print",
        "--buffermode=On",
        "--page-width", str(pw),
        "--page-height", str(ph),
        "-x", str(pw),
        "-y", str(ph),
    ]
    if batch_count is not None:
        cmd.append(f"--batch-count={int(batch_count)}")
    if use_ald:
        cmd.append("--ald=yes")
    if s.double_feed_stop:
        cmd += ["--df-action", "Stop", "--df-thickness=yes", "--df-length=yes"]
    if s.deskew:
        cmd.append("--swdeskew=yes")
    return cmd


def _format_sane_error(stderr_text, returncode, pages_seen):
    """Return an error message if scanimage ended abnormally, else None."""
    text = (stderr_text or "").strip()
    low = text.lower()
    fatal_tokens = (
        "double feed", "jam", "cover open", "i/o error", "invalid argument",
        "device busy", "access denied", "open of device", "sane_open",
        "failed to", "error during device",
    )
    if any(tok in low for tok in fatal_tokens):
        return text or f"Scanner error (exit code {returncode})."
    out_of_docs = "out of documents" in low or "no docs" in low
    if out_of_docs:
        if pages_seen == 0:
            return "No sheets detected in the feeder. Load answer sheets into the ADF and try again."
        return None
    if returncode != 0:
        return text or f"scanimage exited with code {returncode}."
    return None


def scan_one_sample(s: Settings, out_path):
    """Scan the front side of a single sheet to out_path (PNG) for barcode calibration."""
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if s.source == "twain":
        stop = threading.Event()
        gen = twain_pages(
            stop, s.dpi, duplex=False, device=s.twain_device,
            mode=s.sane_mode, page_size=s.page_size, max_pages=1,
        )
        try:
            _, img = next(gen)
        except StopIteration:
            raise RuntimeError("No sample page was scanned. Check that a sheet is loaded in the ADF.")
        finally:
            stop.set()
            gen.close()
        ok, buf = cv2.imencode(".png", img)
        if not ok:
            raise RuntimeError("Could not encode the scanned sample image.")
        out_path.write_bytes(buf.tobytes())
        return out_path

    scanimage, device = _resolve_sane_device(s)
    with tempfile.TemporaryDirectory(prefix="booklet_sample_") as tmp:
        pattern = str(Path(tmp) / "sample_%05d.pnm")
        cmd = build_sane_command(scanimage, device, pattern, s, duplex=False, batch_count=1)
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=60, check=False)
        files = [Path(line.strip()) for line in res.stdout.splitlines() if line.strip()]
        files = [p for p in files if p.is_file()]
        if not files:
            err = _format_sane_error(res.stderr, res.returncode, 0)
            raise RuntimeError(err or "No sample page was scanned.")
        img = imread_any(files[0])
        if img is None:
            raise RuntimeError("Could not decode the scanned sample image.")
        ok, buf = cv2.imencode(".png", img)
        if not ok:
            raise RuntimeError("Could not encode the scanned sample image.")
        out_path.write_bytes(buf.tobytes())
        return out_path


def sane_pages(stop_event, s: Settings):
    """
    Direct scanner control via SANE `scanimage` (macOS/Linux USB, e.g. Ricoh fi-8170).
    Terminates `scanimage` immediately when stop_event is set or the generator closes.
    """
    scanimage, device = _resolve_sane_device(s)
    done_event = threading.Event()
    stderr_lines = []

    def _stop_proc(proc):
        if proc.poll() is not None:
            return
        try:
            proc.terminate()
        except OSError:
            return
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            try:
                proc.kill()
            except OSError:
                pass
            proc.wait(timeout=2)

    with tempfile.TemporaryDirectory(prefix="booklet_scan_") as tmp:
        pattern = str(Path(tmp) / "page_%05d.pnm")
        cmd = build_sane_command(scanimage, device, pattern, s)
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
        )

        def _read_stderr():
            try:
                for line in proc.stderr:
                    stderr_lines.append(line.rstrip("\n"))
            except Exception:
                pass

        def _watch_stop():
            while not done_event.is_set():
                if stop_event.wait(0.1):
                    _stop_proc(proc)
                    return

        t_err = threading.Thread(target=_read_stderr, daemon=True)
        t_stop = threading.Thread(target=_watch_stop, daemon=True)
        t_err.start()
        t_stop.start()

        pages_seen = 0
        completed = False
        try:
            for line in proc.stdout:
                if stop_event.is_set():
                    break
                p = Path(line.strip())
                if not p.name or not p.is_file():
                    continue
                img = imread_any(p)
                try:
                    p.unlink()
                except OSError:
                    pass
                if img is None:
                    continue
                pages_seen += 1
                yield None, img
            completed = True
        finally:
            done_event.set()
            _stop_proc(proc)
            if proc.stdout:
                proc.stdout.close()
            t_err.join(timeout=2)
            if proc.stderr:
                proc.stderr.close()
            proc.wait(timeout=2)

        if completed and not stop_event.is_set():
            err = _format_sane_error("\n".join(stderr_lines), proc.returncode, pages_seen)
            if err:
                raise RuntimeError(err)


def _open_source_manager(twain):
    """Open the TWAIN Data Source Manager, choosing the DLL that matches Python's bitness."""
    import os
    import struct
    bits = struct.calcsize("P") * 8
    win = os.environ.get("WINDIR", r"C:\Windows")
    # On 64-bit Windows: System32 holds the 64-bit DLL, SysWOW64 the 32-bit one.
    # A 32-bit Python on 64-bit Windows sees SysWOW64 as "System32", so check both.
    folders = [os.path.join(win, "System32"), os.path.join(win, "SysWOW64")]
    candidates = [None] + [os.path.join(f, "twaindsm.dll") for f in folders]
    errors = []
    for dll in candidates:
        try:
            if dll is None:
                return twain.SourceManager(0)
            if os.path.exists(dll):
                return twain.SourceManager(0, dsm_name=dll)
        except Exception as e:
            errors.append(f"{dll or 'default'}: {e}")
    raise RuntimeError(
        f"Could not load twaindsm.dll for {bits}-bit Python. Tried: "
        + " | ".join(errors)
        + ". Install the matching TWAIN driver and DSM for your scanner, "
        + "or use Watch folder mode."
    )


def _list_twain64_sources():
    try:
        import twain
    except Exception:
        return []
    sm = None
    try:
        sm = _open_source_manager(twain)
        raw = getattr(sm, "source_list", None)
        if raw is None:
            raw = sm.GetSourceList()
        return [str(x).strip() for x in (raw or []) if str(x).strip()]
    except Exception:
        return []
    finally:
        if sm is not None:
            try:
                sm.close()
            except Exception:
                pass


def _list_twain32_sources():
    cmd_prefix = _twain_bridge_cmd()
    if not cmd_prefix:
        return []
    try:
        res = subprocess.run(
            cmd_prefix + ["--list"],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=20, check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        data = json.loads((res.stdout or "[]").strip() or "[]")
        if isinstance(data, list):
            return [str(x).strip() for x in data if str(x).strip()]
    except Exception:
        pass
    return []


def list_twain_devices():
    """Return list of (device_id, label) tuples for both 64-bit and 32-bit TWAIN drivers."""
    devices = []
    seen = set()
    for name in _list_twain64_sources():
        dev_id = f"64:{name}"
        if dev_id not in seen:
            seen.add(dev_id)
            devices.append((dev_id, f"{name} [64-bit]"))
    for name in _list_twain32_sources():
        dev_id = f"32:{name}"
        if dev_id not in seen:
            seen.add(dev_id)
            devices.append((dev_id, f"{name} [32-bit]"))
    devices.sort(key=lambda item: (0 if "fi-8170" in item[0].lower() else 1, item[1].lower()))
    return devices


def _dib_bytes_to_bmp(dib_bytes):
    """Convert raw DIB bytes to BMP bytes, fixing palette offset when biClrUsed == 0."""
    import struct
    if len(dib_bytes) < 40:
        raise RuntimeError(f"Invalid DIB data (length {len(dib_bytes)}).")
    (
        bi_size, _bi_w, _bi_h, _bi_planes, bi_bpp,
        bi_comp, _bi_img, _xp, _yp, bi_clr_used, _bi_imp,
    ) = struct.unpack_from("<IiiHHIIiiII", dib_bytes, 0)
    palette_entries = bi_clr_used if bi_clr_used else ((1 << bi_bpp) if bi_bpp <= 8 else 0)
    masks_bytes = 12 if (bi_size == 40 and bi_comp == 3) else 0
    bits_offset = 14 + bi_size + palette_entries * 4 + masks_bytes
    file_size = 14 + len(dib_bytes)
    header = struct.pack("<2sIHHI", b"BM", file_size, 0, 0, bits_offset)
    return header + dib_bytes


def _twain32_pages(stop_event, dpi=200, duplex=True, source_name="",
                   mode="Color", page_size="A4", max_pages=0):
    cmd_prefix = _twain_bridge_cmd()
    if not cmd_prefix:
        raise RuntimeError(
            "32-bit TWAIN bridge (windows\\twain_bridge_x86.exe or `py -3-32` with pytwain) "
            "was not found. Install a 64-bit TWAIN driver (e.g. PaperStream IP (TWAIN x64)) "
            "or install 32-bit Python + pytwain, or use Watch folder mode."
        )
    done_event = threading.Event()
    bridge_err = None
    stderr_lines = []

    def _stop_proc(proc):
        if proc.poll() is not None:
            return
        try:
            if proc.stdin and not proc.stdin.closed:
                proc.stdin.write("STOP\n")
                proc.stdin.flush()
        except OSError:
            pass
        try:
            proc.wait(timeout=3)
            return
        except subprocess.TimeoutExpired:
            pass
        try:
            proc.terminate()
        except OSError:
            return
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            try:
                proc.kill()
            except OSError:
                pass
            proc.wait(timeout=2)

    with tempfile.TemporaryDirectory(prefix="booklet_twain32_") as tmp:
        cmd = cmd_prefix + [
            "--scan",
            "--out-dir", tmp,
            "--dpi", str(int(dpi)),
            "--duplex", "1" if duplex else "0",
            "--mode", str(mode or "Color"),
            "--page-size", str(page_size or "A4"),
        ]
        if source_name:
            cmd += ["--source", source_name]
        if max_pages:
            cmd += ["--max-pages", str(int(max_pages))]

        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )

        def _read_stderr():
            try:
                for line in proc.stderr:
                    stderr_lines.append(line.rstrip("\n"))
            except Exception:
                pass

        def _watch_stop():
            while not done_event.is_set():
                if stop_event.wait(0.1):
                    _stop_proc(proc)
                    return

        t_err = threading.Thread(target=_read_stderr, daemon=True)
        t_stop = threading.Thread(target=_watch_stop, daemon=True)
        t_err.start()
        t_stop.start()

        pages_seen = 0
        completed = False
        try:
            for line in proc.stdout:
                line = line.strip()
                if line.startswith("PAGE "):
                    if stop_event.is_set():
                        break
                    p = Path(line[5:].strip())
                    if not p.is_file():
                        continue
                    img = imread_any(p)
                    try:
                        p.unlink()
                    except OSError:
                        pass
                    if img is None:
                        continue
                    pages_seen += 1
                    yield None, img
                    if max_pages and pages_seen >= max_pages:
                        break
                elif line.startswith("ERR "):
                    bridge_err = line[4:].strip()
                    break
                elif line.startswith("DONE "):
                    break
            completed = True
        finally:
            done_event.set()
            _stop_proc(proc)
            for stream in (proc.stdin, proc.stdout):
                if stream:
                    try:
                        stream.close()
                    except OSError:
                        pass
            t_err.join(timeout=2)
            if proc.stderr:
                try:
                    proc.stderr.close()
                except OSError:
                    pass
            proc.wait(timeout=2)

        if completed and not stop_event.is_set():
            if bridge_err:
                raise RuntimeError(bridge_err)
            if proc.returncode not in (0, None):
                detail = "\n".join(stderr_lines).strip()
                raise RuntimeError(detail or f"32-bit TWAIN helper exited with code {proc.returncode}.")


def _twain64_pages(stop_event, dpi=200, duplex=True, source_name="",
                   mode="Color", page_size="A4", max_pages=0):
    import ctypes as ct
    import struct
    import twain

    WM_QUIT = 0x0012
    hwnd = 0
    if sys.platform == "win32":
        ct.windll.user32.CreateWindowExW.restype = ct.c_void_p
        hwnd = int(ct.windll.user32.CreateWindowExW(
            0, "STATIC", "BookletScannerTWAIN64", 0, 0, 0, 0, 0, 0, 0, 0, 0
        ) or 0)

    win = os.environ.get("WINDIR", r"C:\Windows")
    candidates = [
        os.path.join(win, "System32", "twaindsm.dll"),
        None,
    ]
    sm = None
    for dll in candidates:
        try:
            sm = twain.SourceManager(hwnd) if dll is None else (
                twain.SourceManager(hwnd, dsm_name=dll) if os.path.exists(dll) else None
            )
            if sm is not None:
                break
        except Exception:
            continue
    if sm is None:
        if hwnd:
            ct.windll.user32.DestroyWindow(ct.c_void_p(hwnd))
        raise RuntimeError(
            "Could not load 64-bit twaindsm.dll. Install 64-bit TWAIN DSM from "
            "https://github.com/twain/twain-dsm/releases or select a 32-bit scanner."
        )

    ss = None
    done_event = threading.Event()
    scan_thread_id = ct.windll.kernel32.GetCurrentThreadId() if sys.platform == "win32" else 0

    def _watch_stop():
        while not done_event.is_set():
            if stop_event.wait(0.1):
                if sys.platform == "win32" and scan_thread_id:
                    try:
                        ct.windll.user32.PostThreadMessageW(scan_thread_id, WM_QUIT, 0, 0)
                    except Exception:
                        pass
                return

    t_stop = threading.Thread(target=_watch_stop, daemon=True)
    t_stop.start()

    count = 0
    try:
        ss = sm.open_source(source_name) if source_name else sm.open_source()
        if ss is None:
            raise RuntimeError(
                "No 64-bit TWAIN scanner was selected or found. "
                "Click 'Detect' in TWAIN mode to pick an installed 32-bit or 64-bit scanner."
            )
        caps = [
            (twain.ICAP_UNITS, twain.TWTY_UINT16, twain.TWUN_INCHES),
            (twain.CAP_FEEDERENABLED, twain.TWTY_BOOL, True),
            (twain.CAP_AUTOFEED, twain.TWTY_BOOL, True),
            (twain.CAP_XFERCOUNT, twain.TWTY_INT16, -1),
            (twain.CAP_DUPLEXENABLED, twain.TWTY_BOOL, bool(duplex)),
        ]
        pt = {"color": twain.TWPT_RGB, "gray": twain.TWPT_GRAY, "lineart": twain.TWPT_BW}.get(
            (mode or "Color").strip().lower()
        )
        if pt is not None:
            caps.append((twain.ICAP_PIXELTYPE, twain.TWTY_UINT16, pt))
        sz = {"a4": twain.TWSS_A4, "letter": twain.TWSS_USLETTER,
              "legal": twain.TWSS_USLEGAL, "auto": twain.TWSS_NONE}.get(
            (page_size or "A4").strip().lower()
        )
        if sz is not None:
            caps.append((twain.ICAP_SUPPORTEDSIZES, twain.TWTY_UINT16, sz))
        caps += [
            (twain.ICAP_XRESOLUTION, twain.TWTY_FIX32, float(dpi)),
            (twain.ICAP_YRESOLUTION, twain.TWTY_FIX32, float(dpi)),
        ]
        for cap, typ, val in caps:
            try:
                ss.set_capability(cap, typ, val)
            except Exception:
                pass

        use_file = False
        try:
            res = ss.get_capability(twain.ICAP_XFERMECH)
            if isinstance(res, tuple) and len(res) == 2:
                container = res[1]
                mechs = container[2] if isinstance(container, tuple) and len(container) == 3 else container
                use_file = isinstance(mechs, (list, tuple)) and twain.TWSX_FILE in mechs
        except Exception:
            use_file = False
        if use_file:
            try:
                ss.set_capability(twain.ICAP_XFERMECH, twain.TWTY_UINT16, twain.TWSX_FILE)
            except Exception:
                use_file = False
        if not use_file:
            try:
                ss.set_capability(twain.ICAP_XFERMECH, twain.TWTY_UINT16, twain.TWSX_NATIVE)
            except Exception:
                pass

        ss.request_acquire(False, False)
        msg = twain.structs.MSG()
        done = False
        with tempfile.TemporaryDirectory(prefix="booklet_twain64_") as tmp:
            while not done and not stop_event.is_set():
                if not twain.windows.GetMessage(ct.byref(msg), 0, 0, 0):
                    break
                rc, event = ss._process_event(msg)
                if event == twain.MSG_XFERREADY:
                    more = -1
                    while more and not stop_event.is_set():
                        if use_file:
                            bmp_path = os.path.join(tmp, f"page_{count + 1:05d}.bmp")
                            ss.file_xfer_params = (bmp_path, twain.TWFF_BMP)
                            try:
                                more = ss.xfer_image_by_file()
                            except twain.exceptions.DSTransferCancelled:
                                break
                            img = imread_any(bmp_path) if os.path.isfile(bmp_path) else None
                            try:
                                os.unlink(bmp_path)
                            except OSError:
                                pass
                        else:
                            try:
                                handle, more = ss.xfer_image_natively()
                            except twain.exceptions.DSTransferCancelled:
                                break
                            try:
                                ptr = ss._lock(handle)
                                try:
                                    size = 0
                                    try:
                                        size = int(twain.windows.GlobalSize(handle))
                                    except Exception:
                                        size = 0
                                    if size <= 0:
                                        hdr = ct.string_at(ptr, 40)
                                        (bi_size, bi_w, bi_h, _, bi_bpp, bi_comp,
                                         bi_img, _, _, bi_clr, _) = struct.unpack_from("<IiiHHIIiiII", hdr, 0)
                                        pal = bi_clr if bi_clr else ((1 << bi_bpp) if bi_bpp <= 8 else 0)
                                        masks = 12 if (bi_size == 40 and bi_comp == 3) else 0
                                        if bi_img <= 0:
                                            stride = ((bi_w * bi_bpp + 31) // 32) * 4
                                            bi_img = stride * abs(bi_h)
                                        size = bi_size + pal * 4 + masks + bi_img
                                    dib = ct.string_at(ptr, size)
                                finally:
                                    ss._unlock(handle)
                            finally:
                                try:
                                    ss._free(handle)
                                except Exception:
                                    pass
                            bmp = _dib_bytes_to_bmp(dib)
                            arr = np.frombuffer(bmp, dtype=np.uint8)
                            img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
                        if img is not None:
                            count += 1
                            yield None, img
                            if max_pages and count >= max_pages:
                                if more:
                                    try:
                                        ss._end_all_xfers()
                                    except Exception:
                                        pass
                                break
                    done = True
                elif event in (twain.MSG_CLOSEDSREQ, twain.MSG_CLOSEDSOK):
                    done = True
                if rc == twain.TWRC_NOTDSEVENT:
                    twain.windows.TranslateMessage(ct.byref(msg))
                    twain.windows.DispatchMessage(ct.byref(msg))
    finally:
        done_event.set()
        if ss is not None:
            if getattr(ss, "_state", "") == "ready":
                try:
                    ss._end_all_xfers()
                except Exception:
                    pass
            if getattr(ss, "_state", "") == "enabled":
                try:
                    ss._disable()
                except Exception:
                    pass
            try:
                ss.close()
            except Exception:
                pass
        if sm is not None:
            try:
                sm.close()
            except Exception:
                pass
        if hwnd and sys.platform == "win32":
            try:
                ct.windll.user32.DestroyWindow(ct.c_void_p(hwnd))
            except Exception:
                pass


def twain_pages(stop_event, dpi=200, duplex=True, device="",
                mode="Color", page_size="A4", max_pages=0):
    """
    Direct scanner control on Windows.
    Supports both 64-bit TWAIN drivers directly and 32-bit TWAIN drivers
    (including Ricoh PaperStream IP "Fjicube") via windows\\twain_bridge_x86.
    """
    dev = (device or "").strip()
    if dev.startswith("32:"):
        yield from _twain32_pages(stop_event, dpi=dpi, duplex=duplex,
                                  source_name=dev[3:], mode=mode,
                                  page_size=page_size, max_pages=max_pages)
        return
    if dev.startswith("64:"):
        yield from _twain64_pages(stop_event, dpi=dpi, duplex=duplex,
                                  source_name=dev[3:], mode=mode,
                                  page_size=page_size, max_pages=max_pages)
        return
    if dev:
        yield from _twain64_pages(stop_event, dpi=dpi, duplex=duplex,
                                  source_name=dev, mode=mode,
                                  page_size=page_size, max_pages=max_pages)
        return

    # Auto-pick: prefer 64-bit if available, otherwise fall back to 32-bit bridge
    sources64 = _list_twain64_sources()
    if sources64:
        yield from _twain64_pages(stop_event, dpi=dpi, duplex=duplex,
                                  source_name=sources64[0], mode=mode,
                                  page_size=page_size, max_pages=max_pages)
        return
    sources32 = _list_twain32_sources()
    if sources32:
        preferred = sorted(sources32, key=lambda n: (0 if "fi-8170" in n.lower() else 1, n.lower()))[0]
        yield from _twain32_pages(stop_event, dpi=dpi, duplex=duplex,
                                  source_name=preferred, mode=mode,
                                  page_size=page_size, max_pages=max_pages)
        return
    raise RuntimeError(
        "No 64-bit or 32-bit TWAIN scanner was detected. "
        "Verify the scanner is connected, powered on, and its TWAIN driver is installed."
    )
