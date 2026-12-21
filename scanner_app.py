"""
scanner_app.py - Desktop app for batch-scanning answer booklets (customtkinter UI).
Run:  python scanner_app.py
"""
import datetime
import json
import os
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox

import customtkinter as ctk
import cv2
from PIL import Image, ImageTk

from scanner_core import (DPI_OPTIONS, FORMATS, PAGE_SIZES, SANE_MODES,
                          BookletBatcher, ScanError, Settings, barcode_rotation,
                          clean_student, default_app_dirs, default_documents_dir,
                          ensure_default_dirs, find_scanimage, folder_pages,
                          imread_any, list_sane_devices, list_twain_devices,
                          parse_pageno, read_all, read_roi, sane_pages,
                          scan_one_sample, twain_pages)

try:
    import winsound
except ImportError:          # not on Windows
    winsound = None

CONFIG_PATH = Path.home() / ".booklet_scanner.json"
UI_PREFS_PATH = Path.home() / ".booklet_scanner_ui.json"

UI_FONT = "Helvetica Neue" if sys.platform == "darwin" else "Segoe UI"
MONO_FONT = "Menlo" if sys.platform == "darwin" else "Consolas"

# ------------------------------------------------------------------ palette (light, dark)
C_BG = ("#F3F5F9", "#0F1218")
C_CARD = ("#FFFFFF", "#181C24")
C_INSET = ("#F8FAFC", "#12161E")
C_BORDER = ("#E2E8F0", "#2A3140")
C_TEXT = ("#0F172A", "#F1F5F9")
C_MUTED = ("#64748B", "#94A3B8")
C_SUBTLE_BTN = ("#EEF2F6", "#232936")
C_SUBTLE_HOVER = ("#E2E8F0", "#2E3647")

C_PRIMARY = "#2563EB"
C_PRIMARY_HOVER = "#1D4ED8"
C_PRIMARY_SOFT = ("#EFF6FF", "#172554")
C_PRIMARY_TEXT = ("#1D4ED8", "#93C5FD")

C_OK = "#059669"
C_OK_HOVER = "#047857"
C_OK_SOFT = ("#ECFDF5", "#064E3B")
C_OK_TEXT = ("#047857", "#6EE7B7")

C_WARN = "#D97706"
C_WARN_SOFT = ("#FFFBEB", "#451A03")
C_WARN_TEXT = ("#B45309", "#FCD34D")

C_ERR = "#DC2626"
C_ERR_HOVER = "#B91C1C"
C_ERR_SOFT = ("#FEF2F2", "#450A0A")
C_ERR_TEXT = ("#B91C1C", "#FCA5A5")

DEFAULT_STUDENT_ROI = [0.10, 0.05, 0.50, 0.12]
DEFAULT_PAGENO_ROI = [0.70, 0.00, 0.30, 0.08]

MODE_LABELS = {
    "twain": "TWAIN",
    "sane": "SANE (USB)",
    "folder": "Watch folder",
}
LABEL_TO_MODE = {v: k for k, v in MODE_LABELS.items()}


def load_ui_theme():
    try:
        data = json.loads(UI_PREFS_PATH.read_text(encoding="utf-8"))
        t = str(data.get("theme", "light")).lower()
        return t if t in ("light", "dark") else "light"
    except (OSError, ValueError):
        return "light"


def save_ui_theme(theme):
    try:
        UI_PREFS_PATH.write_text(json.dumps({"theme": theme}, indent=2), encoding="utf-8")
    except OSError:
        pass


def bgr_to_pil(bgr):
    rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
    return Image.fromarray(rgb)


def to_photo(bgr, max_w, max_h):
    im = bgr_to_pil(bgr)
    im.thumbnail((max_w, max_h))
    return ImageTk.PhotoImage(im), im.size


def to_ctk_image(bgr, max_w, max_h):
    im = bgr_to_pil(bgr)
    im.thumbnail((max_w, max_h))
    return ctk.CTkImage(light_image=im, dark_image=im, size=im.size)


def open_folder(path_str):
    p = Path(path_str) if path_str else None
    if not p:
        return
    try:
        p.mkdir(parents=True, exist_ok=True)
        if sys.platform == "win32":
            os.startfile(str(p))
        elif sys.platform == "darwin":
            subprocess.Popen(["open", str(p)])
        else:
            subprocess.Popen(["xdg-open", str(p)])
    except OSError as e:
        messagebox.showerror("Cannot open folder", f"{p}\n\n{e}")


def available_modes():
    modes = []
    if sys.platform == "win32":
        modes.append("twain")
    if find_scanimage():
        modes.append("sane")
    modes.append("folder")
    return modes


def card(master, **kwargs):
    return ctk.CTkFrame(
        master,
        fg_color=C_CARD,
        border_color=C_BORDER,
        border_width=1,
        corner_radius=12,
        **kwargs,
    )


def format_roi(roi):
    x, y, w, h = roi
    return f"x={x:.2f}, y={y:.2f}, {w:.2f}×{h:.2f}"


# =================================================================== area picker
class AreaPicker(ctk.CTkToplevel):
    """Draw the two barcode areas on a sample scan with live decode feedback."""
    MAXW, MAXH = 860, 620

    def __init__(self, master, settings, image_path, on_save):
        super().__init__(master)
        self.title("Set Barcode Areas")
        self.configure(fg_color=C_BG)
        self.s = settings
        self.on_save = on_save
        self.rois = {
            "student": list(settings.student_roi),
            "pageno": list(settings.pageno_roi),
        }
        self.target = "student"
        self.start = None
        self.raw_img = None
        self._tk_photo = None
        self.dw, self.dh = 600, 400

        # Toolbar
        bar = card(self)
        bar.pack(fill="x", padx=14, pady=(14, 8))

        self.seg = ctk.CTkSegmentedButton(
            bar,
            values=["1. Student (Red)", "2. Page-no (Blue)"],
            command=self._on_target,
            font=(UI_FONT, 12, "bold"),
            fg_color=("#E2E8F0", "#232936"),
            selected_color=C_PRIMARY,
            selected_hover_color=C_PRIMARY_HOVER,
            unselected_color=("#64748B", "#334155"),
            unselected_hover_color=("#475569", "#475569"),
            text_color="#FFFFFF",
        )
        self.seg.set("1. Student (Red)")
        self.seg.pack(side="left", padx=10, pady=10)

        ctk.CTkButton(
            bar, text="Save areas", width=110, height=32,
            fg_color=C_PRIMARY, hover_color=C_PRIMARY_HOVER,
            font=(UI_FONT, 12, "bold"), command=self.save,
        ).pack(side="right", padx=(6, 10), pady=10)

        ctk.CTkButton(
            bar, text="Other image...", width=110, height=32,
            fg_color=C_SUBTLE_BTN, hover_color=C_SUBTLE_HOVER, text_color=C_TEXT,
            font=(UI_FONT, 12), command=self.pick_image,
        ).pack(side="right", padx=4, pady=10)

        ctk.CTkButton(
            bar, text="Reset defaults", width=110, height=32,
            fg_color=C_SUBTLE_BTN, hover_color=C_SUBTLE_HOVER, text_color=C_TEXT,
            font=(UI_FONT, 12), command=self.reset_defaults,
        ).pack(side="right", padx=4, pady=10)

        # Hint
        ctk.CTkLabel(
            self,
            text="Drag a rectangle directly around each barcode (include a bit of white margin around the bars).",
            font=(UI_FONT, 12), text_color=C_MUTED,
        ).pack(anchor="w", padx=18, pady=(0, 6))

        # Canvas container
        wrap = card(self)
        wrap.pack(padx=14, pady=(0, 8))
        bg_hex = "#1E2430" if ctk.get_appearance_mode() == "Dark" else "#E2E8F0"
        self.canvas = tk.Canvas(wrap, cursor="cross", bg=bg_hex, highlightthickness=0)
        self.canvas.pack(padx=10, pady=10)
        self.canvas.bind("<ButtonPress-1>", self.press)
        self.canvas.bind("<B1-Motion>", self.drag)
        self.canvas.bind("<ButtonRelease-1>", self.release)

        # Live decode status bar
        status_bar = card(self)
        status_bar.pack(fill="x", padx=14, pady=(0, 14))
        self.lbl_student_live = ctk.CTkLabel(
            status_bar, text="Student: —", font=(UI_FONT, 12, "bold"), text_color=C_MUTED,
        )
        self.lbl_student_live.pack(side="left", padx=14, pady=10)
        self.lbl_pageno_live = ctk.CTkLabel(
            status_bar, text="Page-no: —", font=(UI_FONT, 12, "bold"), text_color=C_MUTED,
        )
        self.lbl_pageno_live.pack(side="right", padx=14, pady=10)

        self.load(image_path)
        self.transient(master)
        self.lift()
        self.focus_set()

    def _on_target(self, val):
        self.target = "student" if val.startswith("1.") else "pageno"

    def reset_defaults(self):
        self.rois["student"] = list(DEFAULT_STUDENT_ROI)
        self.rois["pageno"] = list(DEFAULT_PAGENO_ROI)
        self.redraw()
        self.update_live_decode()

    def pick_image(self):
        p = filedialog.askopenfilename(
            parent=self, title="Sample first page",
            filetypes=[("Images", "*.jpg *.jpeg *.png *.tif *.tiff *.bmp")],
        )
        if p:
            self.load(p)

    def load(self, path):
        img = imread_any(path)
        if img is None:
            messagebox.showerror("Error", "Cannot open image", parent=self)
            return
        self.raw_img = img
        self._tk_photo, (self.dw, self.dh) = to_photo(img, self.MAXW, self.MAXH)
        self.canvas.config(width=self.dw, height=self.dh)
        self.redraw()
        self.update_live_decode()

    def redraw(self):
        self.canvas.delete("all")
        if self._tk_photo is not None:
            self.canvas.create_image(0, 0, image=self._tk_photo, anchor="nw")
        for key, color, label in (
            ("student", "#DC2626", "STUDENT"),
            ("pageno", "#2563EB", "PAGE NO"),
        ):
            x, y, w, h = self.rois[key]
            x0, y0 = x * self.dw, y * self.dh
            x1, y1 = (x + w) * self.dw, (y + h) * self.dh
            self.canvas.create_rectangle(x0, y0, x1, y1, outline=color, width=3)
            ty = max(10, y0 - 10)
            self.canvas.create_rectangle(x0, ty - 9, x0 + 66, ty + 7, fill=color, outline="")
            self.canvas.create_text(
                x0 + 33, ty - 1, text=label, fill="white",
                font=(UI_FONT, 8, "bold"),
            )

    def press(self, e):
        self.start = (e.x, e.y)

    def drag(self, e):
        if not self.start:
            return
        x0, y0 = self.start
        x1 = min(max(e.x, 0), self.dw)
        y1 = min(max(e.y, 0), self.dh)
        self.rois[self.target] = [
            min(x0, x1) / self.dw,
            min(y0, y1) / self.dh,
            max(0.01, abs(x1 - x0) / self.dw),
            max(0.01, abs(y1 - y0) / self.dh),
        ]
        self.redraw()

    def release(self, _e):
        self.start = None
        self.update_live_decode()

    def update_live_decode(self):
        if self.raw_img is None:
            return
        raw_s = read_roi(self.raw_img, self.rois["student"], self.s.student_format)
        stu = clean_student(raw_s, self.s)
        if stu:
            self.lbl_student_live.configure(
                text=f"Student: {stu}  (OK)", text_color=C_OK_TEXT,
            )
        elif raw_s:
            self.lbl_student_live.configure(
                text=f"Student: '{raw_s}' (rejected by filter)", text_color=C_WARN_TEXT,
            )
        else:
            self.lbl_student_live.configure(
                text="Student: no barcode found", text_color=C_ERR_TEXT,
            )

        raw_p = read_roi(self.raw_img, self.rois["pageno"], self.s.pageno_format)
        pn = parse_pageno(raw_p, self.s)
        if pn is not None:
            self.lbl_pageno_live.configure(
                text=f"Page-no: {pn}  (raw '{raw_p}')", text_color=C_OK_TEXT,
            )
        elif raw_p:
            self.lbl_pageno_live.configure(
                text=f"Page-no: '{raw_p}' (regex no match)", text_color=C_WARN_TEXT,
            )
        else:
            self.lbl_pageno_live.configure(
                text="Page-no: no barcode found", text_color=C_MUTED,
            )

    def save(self):
        self.s.student_roi = self.rois["student"]
        self.s.pageno_roi = self.rois["pageno"]
        cb = self.on_save
        self.destroy()
        cb()


# =================================================================== decode test dialog
class DecodeTestDialog(ctk.CTkToplevel):
    """Structured barcode diagnostics dialog for a single image."""

    def __init__(self, master, image_path, img, settings, on_open_picker):
        super().__init__(master)
        self.title("Barcode Decode Test")
        self.geometry("680x500")
        self.configure(fg_color=C_BG)

        h, w = img.shape[:2]
        hdr = card(self)
        hdr.pack(fill="x", padx=14, pady=(14, 8))
        ctk.CTkLabel(
            hdr, text=Path(image_path).name,
            font=(UI_FONT, 15, "bold"), text_color=C_TEXT,
        ).pack(anchor="w", padx=14, pady=(10, 2))
        ctk.CTkLabel(
            hdr, text=f"{w} × {h} px   •   {image_path}",
            font=(UI_FONT, 11), text_color=C_MUTED,
        ).pack(anchor="w", padx=14, pady=(0, 10))

        # ROI results row
        raw_s = read_roi(img, settings.student_roi, settings.student_format)
        stu = clean_student(raw_s, settings)
        raw_p = read_roi(img, settings.pageno_roi, settings.pageno_format)
        pn = parse_pageno(raw_p, settings)

        row = ctk.CTkFrame(self, fg_color="transparent")
        row.pack(fill="x", padx=14, pady=(0, 8))
        row.grid_columnconfigure((0, 1), weight=1, uniform="roi")

        self._roi_card(
            row, 0, "STUDENT AREA",
            stu if stu else (f"Rejected: {raw_s!r}" if raw_s else "Not found"),
            f"Raw: {raw_s!r}   •   {format_roi(settings.student_roi)}",
            C_OK_TEXT if stu else (C_WARN_TEXT if raw_s else C_ERR_TEXT),
        )
        self._roi_card(
            row, 1, "PAGE-NUMBER AREA",
            f"Page {pn}" if pn is not None else (f"No match: {raw_p!r}" if raw_p else "Not found"),
            f"Raw: {raw_p!r}   •   {format_roi(settings.pageno_roi)}",
            C_OK_TEXT if pn is not None else (C_WARN_TEXT if raw_p else C_MUTED),
        )

        # Full-page barcode list
        list_card = card(self)
        list_card.pack(fill="both", expand=True, padx=14, pady=(0, 10))
        ctk.CTkLabel(
            list_card, text="ALL BARCODES DETECTED ON PAGE",
            font=(UI_FONT, 11, "bold"), text_color=C_MUTED,
        ).pack(anchor="w", padx=14, pady=(10, 4))

        box = ctk.CTkTextbox(
            list_card, font=(MONO_FONT, 11),
            fg_color=C_INSET, border_color=C_BORDER, border_width=1, corner_radius=8,
        )
        box.pack(fill="both", expand=True, padx=12, pady=(0, 12))
        found = read_all(img, "Any")
        if not found:
            box.insert("end", "No barcodes found anywhere on this page.\n"
                              "Try scanning at 300 DPI or increasing contrast.\n")
        else:
            for b in found:
                pos = b.position
                box.insert(
                    "end",
                    f"{b.format.name:<12}  {b.text!r:<24}  "
                    f"x={pos.top_left.x / w:.2f}  y={pos.top_left.y / h:.2f}  "
                    f"rot={barcode_rotation(b)}°\n",
                )
        box.configure(state="disabled")

        # Footer buttons
        foot = ctk.CTkFrame(self, fg_color="transparent")
        foot.pack(fill="x", padx=14, pady=(0, 14))
        ctk.CTkButton(
            foot, text="Adjust barcode areas...", width=180, height=34,
            fg_color=C_PRIMARY, hover_color=C_PRIMARY_HOVER,
            font=(UI_FONT, 12, "bold"),
            command=lambda: (self.destroy(), on_open_picker()),
        ).pack(side="left")
        ctk.CTkButton(
            foot, text="Close", width=90, height=34,
            fg_color=C_SUBTLE_BTN, hover_color=C_SUBTLE_HOVER, text_color=C_TEXT,
            font=(UI_FONT, 12), command=self.destroy,
        ).pack(side="right")

        self.transient(master)
        self.lift()
        self.focus_set()

    def _roi_card(self, parent, col, title, headline, sub, color):
        c = card(parent)
        c.grid(row=0, column=col, sticky="nsew", padx=(0, 6) if col == 0 else (6, 0))
        ctk.CTkLabel(c, text=title, font=(UI_FONT, 10, "bold"), text_color=C_MUTED).pack(
            anchor="w", padx=14, pady=(10, 2)
        )
        ctk.CTkLabel(c, text=headline, font=(UI_FONT, 15, "bold"), text_color=color).pack(
            anchor="w", padx=14
        )
        ctk.CTkLabel(c, text=sub, font=(UI_FONT, 10), text_color=C_MUTED).pack(
            anchor="w", padx=14, pady=(2, 10)
        )


# =================================================================== main window
class App(ctk.CTk):
    def __init__(self):
        self.ui_theme = load_ui_theme()
        ctk.set_appearance_mode(self.ui_theme)
        ctk.set_default_color_theme("blue")
        super().__init__()

        self.title("Answer Booklet Scanner")
        self.geometry("1200x780")
        self.minsize(980, 680)
        self.configure(fg_color=C_BG)

        self.s = ensure_default_dirs(Settings.load(CONFIG_PATH))
        self.modes = available_modes()
        if self.s.source not in self.modes:
            self.s.source = self.modes[0]

        self.q = queue.Queue()
        self.stop_event = threading.Event()
        self.worker = None
        self.sample_path = None
        self.vars = {}
        self._var("source")
        self.device_map = {}
        self._detecting = False
        self._preview_img = None
        self._last_bgr = None
        self.active_tab = "Scan"

        self._build_header()
        self._build_status_banner()

        self.body = ctk.CTkFrame(self, fg_color="transparent")
        self.body.pack(fill="both", expand=True, padx=16, pady=(0, 14))

        self.tab_scan = ctk.CTkFrame(self.body, fg_color="transparent")
        self.tab_setup = ctk.CTkScrollableFrame(
            self.body, fg_color="transparent",
            scrollbar_button_color=C_BORDER,
            scrollbar_button_hover_color=C_MUTED,
        )

        self._build_scan_tab()
        self._build_setup_tab()
        self._bind_setup_scroll()
        self._switch_tab("Scan")
        self._update_mode_visibility()

        self.after(100, self.poll)
        if self.s.source in ("sane", "twain"):
            self.after(250, lambda: self.detect_devices(quiet=True))
        self.protocol("WM_DELETE_WINDOW", self.on_close)

    # ---------------------------------------------------------- state vars
    def _var(self, name, kind=tk.StringVar):
        if name not in self.vars:
            self.vars[name] = kind(value=getattr(self.s, name))
        return self.vars[name]

    # ---------------------------------------------------------- header & status
    def _build_header(self):
        hdr = ctk.CTkFrame(self, fg_color=C_CARD, corner_radius=0, height=62)
        hdr.pack(fill="x")
        hdr.pack_propagate(False)

        brand = ctk.CTkFrame(hdr, fg_color="transparent")
        brand.pack(side="left", padx=18)

        badge = ctk.CTkFrame(brand, width=32, height=32, corner_radius=8, fg_color=C_PRIMARY)
        badge.pack(side="left", padx=(0, 10))
        badge.pack_propagate(False)
        ctk.CTkLabel(badge, text="AB", font=(UI_FONT, 12, "bold"), text_color="white").place(
            relx=0.5, rely=0.5, anchor="center"
        )

        titles = ctk.CTkFrame(brand, fg_color="transparent")
        titles.pack(side="left")
        ctk.CTkLabel(
            titles, text="Answer Booklet Scanner",
            font=(UI_FONT, 15, "bold"), text_color=C_TEXT,
        ).pack(anchor="w")
        ctk.CTkLabel(
            titles, text="Batch barcode scanning & auto-orientation",
            font=(UI_FONT, 11), text_color=C_MUTED,
        ).pack(anchor="w")

        self.nav_seg = ctk.CTkSegmentedButton(
            hdr, values=["Scan", "Setup & Barcodes"],
            command=self._switch_tab,
            height=34, font=(UI_FONT, 12, "bold"),
            fg_color=("#E2E8F0", "#232936"),
            selected_color=C_PRIMARY, selected_hover_color=C_PRIMARY_HOVER,
            unselected_color=("#64748B", "#334155"), unselected_hover_color=("#475569", "#475569"),
            text_color="#FFFFFF",
        )
        self.nav_seg.set("Scan")
        self.nav_seg.pack(side="left", padx=32)

        right = ctk.CTkFrame(hdr, fg_color="transparent")
        right.pack(side="right", padx=18)

        self.btn_theme = ctk.CTkButton(
            right,
            text="Dark" if self.ui_theme == "light" else "Light",
            width=68, height=30, corner_radius=8,
            fg_color=C_SUBTLE_BTN, hover_color=C_SUBTLE_HOVER, text_color=C_TEXT,
            font=(UI_FONT, 11, "bold"),
            command=self._toggle_theme,
        )
        self.btn_theme.pack(side="right")

        self.mode_pill = ctk.CTkLabel(
            right, text=MODE_LABELS.get(self.s.source, self.s.source),
            font=(UI_FONT, 11, "bold"),
            fg_color=C_PRIMARY_SOFT, text_color=C_PRIMARY_TEXT,
            corner_radius=12, padx=12, pady=4,
        )
        self.mode_pill.pack(side="right", padx=(0, 10))

        # Subtle bottom divider line
        ctk.CTkFrame(self, height=1, fg_color=C_BORDER, corner_radius=0).pack(fill="x")

    def _build_status_banner(self):
        self.status_frame = ctk.CTkFrame(
            self, fg_color=C_PRIMARY_SOFT, border_color=C_BORDER,
            border_width=1, corner_radius=10, height=50,
        )
        self.status_frame.pack(fill="x", padx=16, pady=(12, 10))
        self.status_frame.pack_propagate(False)

        self.status_dot = ctk.CTkFrame(
            self.status_frame, width=10, height=10, corner_radius=5, fg_color=C_PRIMARY,
        )
        self.status_dot.pack(side="left", padx=(16, 10))

        self.status_label = ctk.CTkLabel(
            self.status_frame, text="READY",
            font=(UI_FONT, 15, "bold"), text_color=C_PRIMARY_TEXT,
        )
        self.status_label.pack(side="left")

        self.status_hint = ctk.CTkLabel(
            self.status_frame,
            text="Load answer booklets into the feeder and press START SCAN.",
            font=(UI_FONT, 12), text_color=C_MUTED,
        )
        self.status_hint.pack(side="left", padx=14)

    def _switch_tab(self, name):
        self.active_tab = name
        self.nav_seg.set(name)
        if name == "Scan":
            self.tab_setup.pack_forget()
            self.tab_scan.pack(fill="both", expand=True)
        else:
            self.tab_scan.pack_forget()
            self.tab_setup.pack(fill="both", expand=True)
            self._refresh_roi_summary()

    def _toggle_theme(self):
        self.ui_theme = "dark" if self.ui_theme == "light" else "light"
        ctk.set_appearance_mode(self.ui_theme)
        self.btn_theme.configure(text="Dark" if self.ui_theme == "light" else "Light")
        save_ui_theme(self.ui_theme)

    # ---------------------------------------------------------- TAB 1: SCAN
    def _build_scan_tab(self):
        self.tab_scan.grid_columnconfigure(0, weight=0, minsize=310)
        self.tab_scan.grid_columnconfigure(1, weight=1)
        self.tab_scan.grid_rowconfigure(0, weight=1)

        # ---- Left control panel
        left = card(self.tab_scan, width=310)
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 12))
        left.grid_propagate(False)

        pad = {"padx": 16}
        ctk.CTkLabel(
            left, text="JOB CONTROLS", font=(UI_FONT, 11, "bold"), text_color=C_MUTED,
        ).pack(anchor="w", pady=(16, 8), **pad)

        # Scanner mode segmented control (only modes valid on this OS)
        ctk.CTkLabel(left, text="Scanner mode", font=(UI_FONT, 12), text_color=C_TEXT).pack(
            anchor="w", **pad
        )
        mode_labels = [MODE_LABELS[m] for m in self.modes]
        self.mode_seg = ctk.CTkSegmentedButton(
            left, values=mode_labels, command=self._on_mode_label_change,
            height=32, font=(UI_FONT, 12, "bold"),
            fg_color=("#E2E8F0", "#232936"),
            selected_color=C_PRIMARY, selected_hover_color=C_PRIMARY_HOVER,
            unselected_color=("#64748B", "#334155"), unselected_hover_color=("#475569", "#475569"),
            text_color="#FFFFFF",
        )
        self.mode_seg.set(MODE_LABELS[self.s.source])
        self.mode_seg.pack(fill="x", pady=(4, 12), **pad)

        # Mode-specific container (Device+Detect OR Watch folder)
        self.source_box = ctk.CTkFrame(left, fg_color="transparent")
        self.source_box.pack(fill="x", **pad)

        self.dev_section = ctk.CTkFrame(self.source_box, fg_color="transparent")
        ctk.CTkLabel(
            self.dev_section, text="Scanner device", font=(UI_FONT, 12), text_color=C_TEXT,
        ).pack(anchor="w")
        dev_row = ctk.CTkFrame(self.dev_section, fg_color="transparent")
        dev_row.pack(fill="x", pady=(4, 10))
        self.dev_var = tk.StringVar(
            value=self.s.twain_device if self.s.source == "twain" else self.s.sane_device
        )
        self.dev_combo = ctk.CTkComboBox(
            dev_row, variable=self.dev_var, values=[], height=32,
            font=(UI_FONT, 11), border_color=C_BORDER, fg_color=C_INSET,
            button_color=C_SUBTLE_BTN, button_hover_color=C_SUBTLE_HOVER,
        )
        self.dev_combo.pack(side="left", fill="x", expand=True)
        ctk.CTkButton(
            dev_row, text="Detect", width=62, height=32,
            fg_color=C_SUBTLE_BTN, hover_color=C_SUBTLE_HOVER, text_color=C_TEXT,
            font=(UI_FONT, 11, "bold"), command=self.detect_devices,
        ).pack(side="left", padx=(6, 0))

        self.watch_section = ctk.CTkFrame(self.source_box, fg_color="transparent")
        ctk.CTkLabel(
            self.watch_section, text="Watch folder (scanner saves here)",
            font=(UI_FONT, 12), text_color=C_TEXT,
        ).pack(anchor="w")
        wrow = ctk.CTkFrame(self.watch_section, fg_color="transparent")
        wrow.pack(fill="x", pady=(4, 10))
        wv = self._var("watch_dir")
        ctk.CTkEntry(
            wrow, textvariable=wv, height=32, font=(UI_FONT, 11),
            border_color=C_BORDER, fg_color=C_INSET,
        ).pack(side="left", fill="x", expand=True)
        ctk.CTkButton(
            wrow, text="...", width=36, height=32,
            fg_color=C_SUBTLE_BTN, hover_color=C_SUBTLE_HOVER, text_color=C_TEXT,
            command=lambda: wv.set(filedialog.askdirectory() or wv.get()),
        ).pack(side="left", padx=(6, 0))

        # Pages per booklet segmented control + custom entry
        ctk.CTkLabel(
            left, text="Pages per booklet", font=(UI_FONT, 12), text_color=C_TEXT,
        ).pack(anchor="w", **pad)
        ppb_var = self._var("pages_per_booklet", tk.IntVar)
        self._preset_ppb = ("16", "32", "40")
        cur_ppb = str(ppb_var.get())
        self.ppb_custom_var = tk.StringVar(value=cur_ppb)
        self.ppb_seg = ctk.CTkSegmentedButton(
            left, values=["16", "32", "40", "Custom"],
            command=self._on_ppb_select,
            height=32, font=(UI_FONT, 12, "bold"),
            fg_color=("#E2E8F0", "#232936"),
            selected_color=C_PRIMARY, selected_hover_color=C_PRIMARY_HOVER,
            unselected_color=("#64748B", "#334155"), unselected_hover_color=("#475569", "#475569"),
            text_color="#FFFFFF",
        )
        self.ppb_seg.set(cur_ppb if cur_ppb in self._preset_ppb else "Custom")
        self.ppb_seg.pack(fill="x", pady=(4, 6), **pad)

        self.ppb_custom_row = ctk.CTkFrame(left, fg_color="transparent")
        self.ppb_custom_entry = ctk.CTkEntry(
            self.ppb_custom_row, textvariable=self.ppb_custom_var,
            placeholder_text="Enter pages (e.g. 24)", height=30,
            font=(MONO_FONT, 11), border_color=C_BORDER, fg_color=C_INSET,
        )
        self.ppb_custom_entry.pack(side="left", fill="x", expand=True)
        self.ppb_custom_entry.bind("<Return>", lambda _e: self._apply_custom_ppb(show_popup=True))
        ctk.CTkButton(
            self.ppb_custom_row, text="Set", width=52, height=30,
            fg_color=C_PRIMARY, hover_color=C_PRIMARY_HOVER,
            font=(UI_FONT, 11, "bold"),
            command=lambda: self._apply_custom_ppb(show_popup=True),
        ).pack(side="left", padx=(6, 0))
        if cur_ppb not in self._preset_ppb:
            self.ppb_custom_row.pack(fill="x", pady=(0, 8), **pad)

        # Compact switches
        self._switches_anchor = ctk.CTkFrame(left, fg_color="transparent")
        self._switches_anchor.pack(fill="x", pady=(6, 0))
        ctk.CTkSwitch(
            self._switches_anchor, text="Duplex (front & back)",
            variable=self._var("sane_duplex", tk.BooleanVar),
            progress_color=C_PRIMARY, font=(UI_FONT, 12),
        ).pack(anchor="w", pady=(0, 8), **pad)
        ctk.CTkSwitch(
            self._switches_anchor, text="Auto-orient & deskew",
            variable=self._var("auto_orient", tk.BooleanVar),
            progress_color=C_PRIMARY, font=(UI_FONT, 12),
        ).pack(anchor="w", pady=(0, 14), **pad)

        # Primary Start / Stop actions
        ctk.CTkFrame(left, height=1, fg_color=C_BORDER).pack(fill="x", padx=16, pady=(0, 14))

        self.btn_start = ctk.CTkButton(
            left, text="START SCAN", height=48, corner_radius=10,
            fg_color=C_OK, hover_color=C_OK_HOVER,
            font=(UI_FONT, 15, "bold"), command=self.start,
        )
        self.btn_start.pack(fill="x", pady=(0, 8), **pad)

        self.btn_stop = ctk.CTkButton(
            left, text="STOP", height=38, corner_radius=10,
            fg_color=C_ERR, hover_color=C_ERR_HOVER,
            font=(UI_FONT, 13, "bold"), state="disabled", command=self.stop,
        )
        self.btn_stop.pack(fill="x", **pad)

        # Bottom quick actions pinned neatly
        quick = ctk.CTkFrame(left, fg_color="transparent")
        quick.pack(side="bottom", fill="x", padx=16, pady=16)
        ctk.CTkFrame(quick, height=1, fg_color=C_BORDER).pack(fill="x", pady=(0, 12))
        ctk.CTkLabel(
            quick, text="QUICK ACTIONS", font=(UI_FONT, 10, "bold"), text_color=C_MUTED,
        ).pack(anchor="w", pady=(0, 6))

        qrow = ctk.CTkFrame(quick, fg_color="transparent")
        qrow.pack(fill="x", pady=(0, 6))
        qrow.grid_columnconfigure((0, 1), weight=1, uniform="q")
        ctk.CTkButton(
            qrow, text="Open PDFs", height=32,
            fg_color=C_SUBTLE_BTN, hover_color=C_SUBTLE_HOVER, text_color=C_TEXT,
            font=(UI_FONT, 11, "bold"),
            command=lambda: open_folder(self.vars["out_dir"].get()),
        ).grid(row=0, column=0, sticky="ew", padx=(0, 4))
        ctk.CTkButton(
            qrow, text="Open Errors", height=32,
            fg_color=C_SUBTLE_BTN, hover_color=C_SUBTLE_HOVER, text_color=C_TEXT,
            font=(UI_FONT, 11, "bold"),
            command=lambda: open_folder(self.vars["error_dir"].get()),
        ).grid(row=0, column=1, sticky="ew", padx=(4, 0))

        self.btn_sample_quick = ctk.CTkButton(
            quick, text="Scan 1 sample page (calibrate)", height=32,
            fg_color=C_PRIMARY_SOFT, hover_color=C_BORDER, text_color=C_PRIMARY_TEXT,
            font=(UI_FONT, 11, "bold"), command=self.scan_sample,
        )
        self.btn_sample_quick.pack(fill="x")

        # ---- Right dashboard area
        right = ctk.CTkFrame(self.tab_scan, fg_color="transparent")
        right.grid(row=0, column=1, sticky="nsew")
        right.grid_columnconfigure(0, weight=5)
        right.grid_columnconfigure(1, weight=6)
        right.grid_rowconfigure(2, weight=1)

        # KPI cards row
        kpi = ctk.CTkFrame(right, fg_color="transparent")
        kpi.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 8))
        kpi.grid_columnconfigure((0, 1, 2, 3), weight=1, uniform="kpi")

        self.kpi_student = self._kpi_card(kpi, 0, "CURRENT STUDENT", "—", C_TEXT)
        self.kpi_page = self._kpi_card(kpi, 1, "BOOKLET PAGE", f"0 / {self.s.pages_per_booklet}", C_PRIMARY_TEXT)
        self.kpi_saved = self._kpi_card(kpi, 2, "BOOKLETS SAVED", "0", C_OK_TEXT)
        self.kpi_total = self._kpi_card(kpi, 3, "PAGES SCANNED", "0", C_TEXT)

        # Progress bar strip
        prog_card = card(right)
        prog_card.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(0, 10))
        prow = ctk.CTkFrame(prog_card, fg_color="transparent")
        prow.pack(fill="x", padx=14, pady=10)
        self.bar = ctk.CTkProgressBar(prow, height=10, progress_color=C_OK, fg_color=C_SUBTLE_BTN)
        self.bar.set(0)
        self.bar.pack(side="left", fill="x", expand=True)
        self.lbl_pct = ctk.CTkLabel(
            prow, text="0%", width=44, font=(UI_FONT, 11, "bold"), text_color=C_MUTED,
        )
        self.lbl_pct.pack(side="left", padx=(10, 0))

        # Live preview card
        prev_card = card(right)
        prev_card.grid(row=2, column=0, sticky="nsew", padx=(0, 6))
        phdr = ctk.CTkFrame(prev_card, fg_color="transparent")
        phdr.pack(fill="x", padx=14, pady=(12, 6))
        ctk.CTkLabel(
            phdr, text="LIVE PREVIEW", font=(UI_FONT, 11, "bold"), text_color=C_MUTED,
        ).pack(side="left")
        self.orient_badge = ctk.CTkLabel(
            phdr, text="", font=(UI_FONT, 10, "bold"),
            fg_color="transparent", text_color=C_PRIMARY_TEXT,
            corner_radius=10, padx=8, pady=2,
        )
        self.orient_badge.pack(side="right")

        self.prev_well = ctk.CTkFrame(
            prev_card, fg_color=C_INSET, border_color=C_BORDER,
            border_width=1, corner_radius=8,
        )
        self.prev_well.pack(fill="both", expand=True, padx=12, pady=(0, 12))
        self.preview_lbl = ctk.CTkLabel(
            self.prev_well,
            text="No page scanned yet\n\nLoad sheets and press START SCAN\nto preview each page here.",
            font=(UI_FONT, 12), text_color=C_MUTED, justify="center",
        )
        self.preview_lbl.place(relx=0.5, rely=0.5, anchor="center")

        # Activity log card
        log_card = card(right)
        log_card.grid(row=2, column=1, sticky="nsew", padx=(6, 0))
        lhdr = ctk.CTkFrame(log_card, fg_color="transparent")
        lhdr.pack(fill="x", padx=14, pady=(10, 4))
        ctk.CTkLabel(
            lhdr, text="ACTIVITY LOG", font=(UI_FONT, 11, "bold"), text_color=C_MUTED,
        ).pack(side="left")
        ctk.CTkButton(
            lhdr, text="Clear", width=56, height=24, corner_radius=6,
            fg_color=C_SUBTLE_BTN, hover_color=C_SUBTLE_HOVER, text_color=C_TEXT,
            font=(UI_FONT, 10, "bold"), command=self._clear_log,
        ).pack(side="right")
        ctk.CTkButton(
            lhdr, text="Copy", width=56, height=24, corner_radius=6,
            fg_color=C_SUBTLE_BTN, hover_color=C_SUBTLE_HOVER, text_color=C_TEXT,
            font=(UI_FONT, 10, "bold"), command=self._copy_log,
        ).pack(side="right", padx=(0, 6))

        self.log = ctk.CTkTextbox(
            log_card, font=(MONO_FONT, 11),
            fg_color=C_INSET, border_color=C_BORDER, border_width=1, corner_radius=8,
            wrap="word",
        )
        self.log.pack(fill="both", expand=True, padx=12, pady=(0, 12))
        self.log.tag_config("err", foreground="#DC2626")
        self.log.tag_config("ok", foreground="#059669")
        self.log.tag_config("warn", foreground="#D97706")
        self.log.tag_config("info", foreground="#2563EB")
        self.log.tag_config("muted", foreground="#64748B")
        self.log.configure(state="disabled")

    def _kpi_card(self, parent, col, title, value, val_color):
        c = card(parent)
        padx = (0, 5) if col == 0 else ((5, 0) if col == 3 else (5, 5))
        c.grid(row=0, column=col, sticky="ew", padx=padx)
        ctk.CTkLabel(
            c, text=title, font=(UI_FONT, 10, "bold"), text_color=C_MUTED,
        ).pack(anchor="w", padx=14, pady=(11, 2))
        lbl = ctk.CTkLabel(
            c, text=value, font=(UI_FONT, 19, "bold"), text_color=val_color,
        )
        lbl.pack(anchor="w", padx=14, pady=(0, 11))
        return lbl

    # ---------------------------------------------------------- TAB 2: SETUP & BARCODES
    def _build_setup_tab(self):
        self.tab_setup.grid_columnconfigure(0, weight=1)
        self.tab_setup.grid_columnconfigure(1, weight=1)

        # ---- Card 1: Output folders
        fc = card(self.tab_setup)
        fc.grid(row=0, column=0, sticky="nsew", padx=(0, 6), pady=(0, 12))
        ctk.CTkLabel(
            fc, text="OUTPUT FOLDERS", font=(UI_FONT, 11, "bold"), text_color=C_MUTED,
        ).pack(anchor="w", padx=16, pady=(14, 2))
        ctk.CTkLabel(
            fc, text="Created automatically in your Documents folder.",
            font=(UI_FONT, 11), text_color=C_MUTED,
        ).pack(anchor="w", padx=16, pady=(0, 10))

        self._setup_folder_row(fc, "Finished PDFs (ScannedPDFs)", "out_dir")
        self._setup_folder_row(fc, "Error / partial stacks (Errors)", "error_dir")
        self._setup_folder_row(fc, "Watch folder input (ScanInput)", "watch_dir")

        ctk.CTkButton(
            fc, text="Reset to Documents defaults", height=32,
            fg_color=C_SUBTLE_BTN, hover_color=C_SUBTLE_HOVER, text_color=C_TEXT,
            font=(UI_FONT, 11, "bold"), command=self._reset_folders,
        ).pack(anchor="w", padx=16, pady=(6, 16))

        # ---- Card 2: Scanner options
        oc = card(self.tab_setup)
        oc.grid(row=0, column=1, sticky="nsew", padx=(6, 0), pady=(0, 12))
        ctk.CTkLabel(
            oc, text="SCANNER & IMAGE OPTIONS", font=(UI_FONT, 11, "bold"), text_color=C_MUTED,
        ).pack(anchor="w", padx=16, pady=(14, 10))

        grid = ctk.CTkFrame(oc, fg_color="transparent")
        grid.pack(fill="x", padx=16)
        grid.grid_columnconfigure((0, 1, 2), weight=1, uniform="opt")

        self._opt_menu(grid, 0, "Page size", "page_size", list(PAGE_SIZES), tk.StringVar)
        self._opt_menu(grid, 1, "Color mode", "sane_mode", SANE_MODES, tk.StringVar)
        self._opt_menu(grid, 2, "Resolution (DPI)", "dpi", [str(d) for d in DPI_OPTIONS], tk.IntVar)

        ctk.CTkFrame(oc, height=1, fg_color=C_BORDER).pack(fill="x", padx=16, pady=12)

        ctk.CTkSwitch(
            oc, text="Auto-orient pages (90° / 180° / 270°)",
            variable=self._var("auto_orient", tk.BooleanVar),
            progress_color=C_PRIMARY, font=(UI_FONT, 12),
        ).pack(anchor="w", padx=16, pady=(0, 8))
        ctk.CTkSwitch(
            oc, text="Software deskew (straighten tilted sheets)",
            variable=self._var("deskew", tk.BooleanVar),
            progress_color=C_PRIMARY, font=(UI_FONT, 12),
        ).pack(anchor="w", padx=16, pady=(0, 8))
        ctk.CTkSwitch(
            oc, text="Double-feed stop (SANE; driver-managed in TWAIN)",
            variable=self._var("double_feed_stop", tk.BooleanVar),
            progress_color=C_PRIMARY, font=(UI_FONT, 12),
        ).pack(anchor="w", padx=16, pady=(0, 16))

        # ---- Card 3: Barcode rules & calibration
        bc = card(self.tab_setup)
        bc.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(0, 12))
        ctk.CTkLabel(
            bc, text="BARCODE RULES & CALIBRATION", font=(UI_FONT, 11, "bold"), text_color=C_MUTED,
        ).pack(anchor="w", padx=16, pady=(14, 10))

        cols = ctk.CTkFrame(bc, fg_color="transparent")
        cols.pack(fill="x", padx=16)
        cols.grid_columnconfigure((0, 1), weight=1, uniform="bc")

        # Left column: Student barcode
        lc = ctk.CTkFrame(cols, fg_color=C_INSET, border_color=C_BORDER, border_width=1, corner_radius=8)
        lc.grid(row=0, column=0, sticky="nsew", padx=(0, 8))
        ctk.CTkLabel(
            lc, text="STUDENT BARCODE (FIRST PAGE)", font=(UI_FONT, 10, "bold"), text_color=C_PRIMARY_TEXT,
        ).pack(anchor="w", padx=14, pady=(12, 8))
        self._bc_option(lc, "Format", "student_format", FORMATS)
        self._bc_entry(lc, "Remove chars (regex)", "student_remove_regex")
        self._bc_entry(lc, "Minimum length", "student_min_len", tk.IntVar)

        # Right column: Page-number barcode
        rc = ctk.CTkFrame(cols, fg_color=C_INSET, border_color=C_BORDER, border_width=1, corner_radius=8)
        rc.grid(row=0, column=1, sticky="nsew", padx=(8, 0))
        ctk.CTkLabel(
            rc, text="PAGE-NUMBER BARCODE (EVERY PAGE)", font=(UI_FONT, 10, "bold"), text_color=C_PRIMARY_TEXT,
        ).pack(anchor="w", padx=14, pady=(12, 8))
        self._bc_option(rc, "Format", "pageno_format", FORMATS)
        self._bc_entry(rc, "Number extract regex", "pageno_regex")
        ctk.CTkSwitch(
            rc, text="Verify page numbers (1, 2, 3...)",
            variable=self._var("check_page_numbers", tk.BooleanVar),
            progress_color=C_PRIMARY, font=(UI_FONT, 12),
        ).pack(anchor="w", padx=14, pady=(6, 6))
        ctk.CTkSwitch(
            rc, text="Stop if page-no barcode unreadable",
            variable=self._var("strict_pageno", tk.BooleanVar),
            progress_color=C_PRIMARY, font=(UI_FONT, 12),
        ).pack(anchor="w", padx=14, pady=(0, 12))

        # ROI summary & calibration buttons
        self.lbl_roi_summary = ctk.CTkLabel(
            bc, text="", font=(MONO_FONT, 11), text_color=C_MUTED,
        )
        self.lbl_roi_summary.pack(anchor="w", padx=16, pady=(12, 8))

        arow = ctk.CTkFrame(bc, fg_color="transparent")
        arow.pack(fill="x", padx=16, pady=(0, 16))
        self.btn_sample = ctk.CTkButton(
            arow, text="Scan 1 sample page (for setup)", height=36,
            fg_color=C_PRIMARY, hover_color=C_PRIMARY_HOVER,
            font=(UI_FONT, 12, "bold"), command=self.scan_sample,
        )
        self.btn_sample.pack(side="left", padx=(0, 8))
        ctk.CTkButton(
            arow, text="Set barcode areas...", height=36,
            fg_color=C_SUBTLE_BTN, hover_color=C_SUBTLE_HOVER, text_color=C_TEXT,
            font=(UI_FONT, 12, "bold"), command=self.open_picker,
        ).pack(side="left", padx=(0, 8))
        ctk.CTkButton(
            arow, text="Test decode on an image...", height=36,
            fg_color=C_SUBTLE_BTN, hover_color=C_SUBTLE_HOVER, text_color=C_TEXT,
            font=(UI_FONT, 12, "bold"), command=self.test_decode,
        ).pack(side="left")

        ctk.CTkButton(
            arow, text="Save settings", height=36, width=120,
            fg_color=C_OK, hover_color=C_OK_HOVER,
            font=(UI_FONT, 12, "bold"),
            command=self._save_settings_clicked,
        ).pack(side="right")

        self._refresh_roi_summary()

    def _setup_folder_row(self, parent, label, name):
        ctk.CTkLabel(parent, text=label, font=(UI_FONT, 12), text_color=C_TEXT).pack(
            anchor="w", padx=16, pady=(2, 3)
        )
        row = ctk.CTkFrame(parent, fg_color="transparent")
        row.pack(fill="x", padx=16, pady=(0, 8))
        v = self._var(name)
        ctk.CTkEntry(
            row, textvariable=v, height=32, font=(UI_FONT, 11),
            border_color=C_BORDER, fg_color=C_INSET,
        ).pack(side="left", fill="x", expand=True)
        ctk.CTkButton(
            row, text="Browse", width=66, height=32,
            fg_color=C_SUBTLE_BTN, hover_color=C_SUBTLE_HOVER, text_color=C_TEXT,
            font=(UI_FONT, 11),
            command=lambda: v.set(filedialog.askdirectory() or v.get()),
        ).pack(side="left", padx=(6, 4))
        ctk.CTkButton(
            row, text="Open", width=54, height=32,
            fg_color=C_SUBTLE_BTN, hover_color=C_SUBTLE_HOVER, text_color=C_TEXT,
            font=(UI_FONT, 11),
            command=lambda: open_folder(v.get()),
        ).pack(side="left")

    def _opt_menu(self, parent, col, label, name, values, kind):
        wrap = ctk.CTkFrame(parent, fg_color="transparent")
        wrap.grid(row=0, column=col, sticky="ew", padx=(0, 6) if col < 2 else 0)
        ctk.CTkLabel(wrap, text=label, font=(UI_FONT, 12), text_color=C_TEXT).pack(anchor="w")
        var = self._var(name, kind)
        menu = ctk.CTkOptionMenu(
            wrap, values=values, height=32, font=(UI_FONT, 12),
            fg_color=C_INSET, button_color=C_SUBTLE_BTN, button_hover_color=C_SUBTLE_HOVER,
            text_color=C_TEXT,
            command=(lambda v, vr=var: vr.set(int(v))) if kind is tk.IntVar else (lambda v, vr=var: vr.set(v)),
        )
        menu.set(str(var.get()))
        menu.pack(fill="x", pady=(4, 0))

    def _bc_option(self, parent, label, name, values):
        row = ctk.CTkFrame(parent, fg_color="transparent")
        row.pack(fill="x", padx=14, pady=(0, 8))
        ctk.CTkLabel(row, text=label, width=130, anchor="w", font=(UI_FONT, 12), text_color=C_TEXT).pack(
            side="left"
        )
        var = self._var(name)
        menu = ctk.CTkOptionMenu(
            row, values=values, variable=var, height=30, font=(UI_FONT, 12),
            fg_color=C_CARD, button_color=C_SUBTLE_BTN, button_hover_color=C_SUBTLE_HOVER,
            text_color=C_TEXT,
        )
        menu.pack(side="left", fill="x", expand=True)

    def _bc_entry(self, parent, label, name, kind=tk.StringVar):
        row = ctk.CTkFrame(parent, fg_color="transparent")
        row.pack(fill="x", padx=14, pady=(0, 8))
        ctk.CTkLabel(row, text=label, width=130, anchor="w", font=(UI_FONT, 12), text_color=C_TEXT).pack(
            side="left"
        )
        ctk.CTkEntry(
            row, textvariable=self._var(name, kind), height=30, font=(MONO_FONT, 11),
            border_color=C_BORDER, fg_color=C_CARD,
        ).pack(side="left", fill="x", expand=True)

    def _bind_setup_scroll(self):
        canvas = getattr(self.tab_setup, "_parent_canvas", None)
        if canvas is not None:
            # 1-pixel scroll increment gives smooth native trackpad scrolling
            canvas.configure(yscrollincrement=1)
        # Prevent CTkScrollableFrame's legacy handler from double-scrolling
        if hasattr(self.tab_setup, "_check_if_valid_scroll"):
            self.tab_setup._check_if_valid_scroll = lambda _w: False

        # Tk 9.0 fires <TouchpadScroll> for macOS / precision trackpads (not bound by CTk)
        try:
            self.bind_all("<TouchpadScroll>", self._on_touchpad_scroll, add="+")
        except tk.TclError:
            pass
        self.bind_all("<MouseWheel>", self._on_global_mousewheel, add="+")
        self.bind_all("<Button-4>", self._on_global_mousewheel, add="+")
        self.bind_all("<Button-5>", self._on_global_mousewheel, add="+")

    def _widget_in_setup(self, widget):
        if widget is None:
            return False
        if isinstance(widget, str):
            try:
                widget = self.nametowidget(widget)
            except (KeyError, tk.TclError):
                return False
        cur = widget
        target = getattr(self.tab_setup, "_parent_frame", self.tab_setup)
        canvas = getattr(self.tab_setup, "_parent_canvas", None)
        while cur is not None:
            if cur is self.tab_setup or cur is target or (canvas is not None and cur is canvas):
                return True
            cur = getattr(cur, "master", None)
        return False

    def _decode_touchpad_delta_y(self, raw_delta):
        try:
            _dx, dy = self.tk.call("tk::PreciseScrollDeltas", raw_delta)
            return int(dy)
        except (tk.TclError, ValueError, TypeError):
            raw = int(raw_delta) & 0xFFFFFFFF
            dy = raw & 0xFFFF
            if dy >= 0x8000:
                dy -= 0x10000
            return dy

    def _setup_can_scroll(self, widget):
        if self.active_tab != "Setup & Barcodes":
            return None
        canvas = getattr(self.tab_setup, "_parent_canvas", None)
        if canvas is None or canvas.yview() == (0.0, 1.0):
            return None
        if not self._widget_in_setup(widget):
            return None
        return canvas

    def _on_touchpad_scroll(self, event):
        canvas = self._setup_can_scroll(getattr(event, "widget", None))
        if canvas is None:
            return
        dy = self._decode_touchpad_delta_y(getattr(event, "delta", 0))
        if dy:
            canvas.yview_scroll(-dy, "units")
        return "break"

    def _on_global_mousewheel(self, event):
        canvas = self._setup_can_scroll(getattr(event, "widget", None))
        if canvas is None:
            return
        if getattr(event, "num", None) == 4:
            pixels = -60
        elif getattr(event, "num", None) == 5:
            pixels = 60
        else:
            delta = getattr(event, "delta", 0)
            if not delta:
                return
            if sys.platform == "darwin":
                pixels = -int(delta) * 12 if abs(delta) < 120 else -int(delta / 120) * 48
            else:
                pixels = -int(delta / 120) * 60 or (-40 if delta > 0 else 40)
        canvas.yview_scroll(pixels, "units")
        return "break"

    def _on_ppb_select(self, value):
        if value == "Custom":
            self.ppb_custom_row.pack(fill="x", padx=16, pady=(0, 8), before=self._switches_anchor)
            self.ppb_custom_entry.focus_set()
            self.ppb_custom_entry.select_range(0, "end")
        else:
            self.ppb_custom_row.pack_forget()
            n = int(value)
            self.vars["pages_per_booklet"].set(n)
            self.ppb_custom_var.set(value)
            if str(self.btn_start.cget("state")) == "normal":
                self.kpi_page.configure(text=f"0 / {n}")

    def _apply_custom_ppb(self, show_popup=False):
        raw = self.ppb_custom_var.get().strip()
        try:
            n = int(raw)
        except ValueError:
            messagebox.showwarning(
                "Invalid page count",
                f"Please enter a whole number for pages per booklet (got {raw!r}).",
                parent=self,
            )
            return False
        if not (1 <= n <= 500):
            messagebox.showwarning(
                "Invalid page count",
                "Pages per booklet must be between 1 and 500.",
                parent=self,
            )
            return False
        self.vars["pages_per_booklet"].set(n)
        if str(self.btn_start.cget("state")) == "normal":
            self.kpi_page.configure(text=f"0 / {n}")
        self.say(f"Pages per booklet set to {n}.", "info")
        if show_popup:
            messagebox.showinfo(
                "Pages per booklet updated",
                f"Pages per booklet is now set to {n}.",
                parent=self,
            )
        return True

    def _save_settings_clicked(self):
        if self.ppb_seg.get() == "Custom" and not self._apply_custom_ppb(show_popup=False):
            return
        self.collect()
        self._refresh_roi_summary()
        self.say("Settings saved.", "ok")
        messagebox.showinfo(
            "Settings saved",
            f"All scanner, folder, and barcode settings have been saved to:\n{CONFIG_PATH}",
            parent=self,
        )

    def _reset_folders(self):
        defaults = default_app_dirs()
        for key, val in defaults.items():
            self.vars[key].set(val)
            Path(val).mkdir(parents=True, exist_ok=True)
        self.collect()
        self.say("Folders reset to Documents\\AnswerBookletScanner defaults.", "info")
        messagebox.showinfo(
            "Folders reset",
            "Folders have been reset to:\n"
            f"• {defaults['out_dir']}\n"
            f"• {defaults['error_dir']}\n"
            f"• {defaults['watch_dir']}",
            parent=self,
        )

    def _refresh_roi_summary(self):
        self.lbl_roi_summary.configure(
            text=(
                f"Active areas   •   Student: [{format_roi(self.s.student_roi)}]   "
                f"•   Page-no: [{format_roi(self.s.pageno_roi)}]"
            )
        )

    # ---------------------------------------------------------- logging & status helpers
    def say(self, msg, tag=None):
        ts = datetime.datetime.now().strftime("%H:%M:%S")
        self.log.configure(state="normal")
        self.log.insert("end", f"{ts}  ", "muted")
        self.log.insert("end", msg + "\n", tag if tag in ("err", "ok", "warn", "info", "muted") else "")
        self.log.see("end")
        self.log.configure(state="disabled")

    def _clear_log(self):
        txt = self.log.get("1.0", "end").strip()
        if not txt:
            return
        if not messagebox.askyesno("Clear activity log", "Clear all entries from the activity log?", parent=self):
            return
        self.log.configure(state="normal")
        self.log.delete("1.0", "end")
        self.log.configure(state="disabled")

    def _copy_log(self):
        txt = self.log.get("1.0", "end").strip()
        if not txt:
            messagebox.showinfo("Activity log", "The activity log is empty.", parent=self)
            return
        self.clipboard_clear()
        self.clipboard_append(txt)
        self.say("Log copied to clipboard.", "info")
        messagebox.showinfo("Log copied", "Activity log has been copied to your clipboard.", parent=self)

    def set_status(self, text, hint, bg, fg, dot):
        self.status_frame.configure(fg_color=bg)
        self.status_dot.configure(fg_color=dot)
        self.status_label.configure(text=text, text_color=fg)
        self.status_hint.configure(text=hint)

    def _set_sample_buttons_state(self, state):
        self.btn_sample.configure(state=state)
        self.btn_sample_quick.configure(state=state)

    # ---------------------------------------------------------- mode & settings sync
    def _on_mode_label_change(self, label):
        mode = LABEL_TO_MODE.get(label, self.modes[0])
        self.vars["source"].set(mode)
        self.s.source = mode
        self.on_source_change()

    def _update_mode_visibility(self):
        src = self.vars["source"].get()
        self.mode_pill.configure(text=MODE_LABELS.get(src, src))
        self.dev_section.pack_forget()
        self.watch_section.pack_forget()
        if src == "folder":
            self.watch_section.pack(fill="x")
            self._set_sample_buttons_state("disabled")
        else:
            self.dev_section.pack(fill="x")
            self._set_sample_buttons_state("normal")

    def _selected_device_id(self):
        raw = self.dev_var.get().strip()
        return self.device_map.get(raw, raw)

    def _sync_device_to_settings(self):
        dev_id = self._selected_device_id()
        src = self.vars["source"].get()
        if src == "twain":
            self.s.twain_device = dev_id
        elif src == "sane":
            self.s.sane_device = dev_id

    def on_source_change(self):
        src = self.vars["source"].get()
        self.device_map = {}
        self.dev_combo.configure(values=[])
        self._update_mode_visibility()
        if src == "twain":
            self.dev_var.set(self.s.twain_device)
            self.detect_devices(quiet=True)
        elif src == "sane":
            self.dev_var.set(self.s.sane_device)
            self.detect_devices(quiet=True)
        else:
            self.dev_var.set("")

    def collect(self):
        for name, var in self.vars.items():
            try:
                setattr(self.s, name, var.get())
            except tk.TclError:
                pass
        self._sync_device_to_settings()
        self.s.save(CONFIG_PATH)

    # ---------------------------------------------------------- scanner detection & calibration
    def detect_devices(self, quiet=False):
        src = self.vars["source"].get()
        if src == "folder":
            if not quiet:
                messagebox.showinfo(
                    "Watch folder mode",
                    "Switch Scanner mode to TWAIN (Windows) or SANE (macOS/Linux) to detect scanners.",
                )
            return
        if src == "twain":
            if self._detecting:
                return
            self._detecting = True
            self.say("Detecting TWAIN scanners (64-bit & 32-bit)...", "info")

            def _work_twain():
                self.q.put(("devices", "twain", list_twain_devices(), quiet))

            threading.Thread(target=_work_twain, daemon=True).start()
            return

        if not find_scanimage():
            if not quiet:
                messagebox.showwarning(
                    "SANE missing",
                    "scanimage not found. On macOS, install sane-backends via `brew install sane-backends`.",
                )
            return
        if self._detecting:
            return
        self._detecting = True
        self.say("Detecting USB scanners (SANE)...", "info")

        def _work():
            self.q.put(("devices", "sane", list_sane_devices(), quiet))

        threading.Thread(target=_work, daemon=True).start()

    def _sample_dest_path(self):
        if self.s.out_dir:
            base = Path(self.s.out_dir).parent
            if base.is_dir():
                return base / "sample_page.png"
        app_dir = default_documents_dir() / "AnswerBookletScanner"
        try:
            app_dir.mkdir(parents=True, exist_ok=True)
            return app_dir / "sample_page.png"
        except OSError:
            return Path(tempfile.gettempdir()) / "booklet_sample_page.png"

    def scan_sample(self):
        self.collect()
        if self.s.source == "sane" and not find_scanimage():
            messagebox.showwarning(
                "SANE missing",
                "scanimage not found. Install sane-backends via `brew install sane-backends`.",
            )
            return
        if self.s.source == "folder":
            messagebox.showinfo(
                "Sample scan",
                "Switch Scanner mode to TWAIN or SANE to scan a sample page directly, "
                "or click 'Set barcode areas...' to pick an existing image.",
            )
            return
        self._set_sample_buttons_state("disabled")
        self.btn_start.configure(state="disabled")
        self.set_status(
            "SCANNING SAMPLE...",
            "Capturing front side of 1 sheet for barcode calibration.",
            C_OK_SOFT, C_OK_TEXT, C_OK,
        )
        sample_dest = self._sample_dest_path()
        self.say("Scanning 1 front-side sample sheet...", "info")

        def _work():
            try:
                p = scan_one_sample(self.s, sample_dest)
                self.q.put(("sample_ok", str(p)))
            except Exception as e:
                self.q.put(("sample_err", f"{type(e).__name__}: {e}"))

        threading.Thread(target=_work, daemon=True).start()

    def open_picker(self):
        self.collect()
        if not self.sample_path or not Path(self.sample_path).is_file():
            default_sample = self._sample_dest_path()
            if default_sample.is_file():
                self.sample_path = str(default_sample)
            else:
                self.sample_path = filedialog.askopenfilename(
                    title="Pick a scanned FIRST page as sample",
                    filetypes=[("Images", "*.jpg *.jpeg *.png *.tif *.tiff *.bmp")],
                )
        if self.sample_path:
            AreaPicker(
                self, self.s, self.sample_path,
                on_save=lambda: (
                    self.s.save(CONFIG_PATH),
                    self._refresh_roi_summary(),
                    self.say("Barcode areas saved.", "ok"),
                    messagebox.showinfo(
                        "Barcode areas saved",
                        "Student and page-number barcode areas have been saved.",
                        parent=self,
                    ),
                ),
            )

    def test_decode(self):
        self.collect()
        p = filedialog.askopenfilename(
            title="Pick a scanned page",
            filetypes=[("Images", "*.jpg *.jpeg *.png *.tif *.tiff *.bmp")],
        )
        if not p:
            return
        self.sample_path = p
        img = imread_any(p)
        if img is None:
            messagebox.showerror("Error", f"Cannot open image: {p}")
            return
        DecodeTestDialog(self, p, img, self.s, on_open_picker=self.open_picker)

    # ---------------------------------------------------------- scanning control
    def start(self):
        if self.ppb_seg.get() == "Custom" and not self._apply_custom_ppb(show_popup=False):
            return
        self.collect()
        s = self.s
        errs = []
        if s.source == "folder" and not Path(s.watch_dir).is_dir():
            errs.append("Choose the folder where the scanner saves images.")
        if s.source == "sane" and not find_scanimage():
            errs.append("SANE (`scanimage`) is not installed. Run `brew install sane-backends`.")
        if not s.out_dir:
            errs.append("Choose the output folder for PDFs.")
        if not s.error_dir:
            errs.append("Choose a folder for error / partial files.")
        if errs:
            messagebox.showwarning("Settings", "\n".join(errs))
            return
        self.stop_event.clear()
        self.bar.set(0)
        self.lbl_pct.configure(text="0%")
        self.kpi_page.configure(text=f"0 / {s.pages_per_booklet}")
        self.btn_start.configure(state="disabled")
        self._set_sample_buttons_state("disabled")
        self.btn_stop.configure(state="normal")
        self._switch_tab("Scan")
        self.set_status(
            "SCANNING",
            f"Processing {s.pages_per_booklet} pages per booklet via {MODE_LABELS.get(s.source, s.source)}.",
            C_OK_SOFT, C_OK_TEXT, C_OK,
        )
        self.say(f"Started ({s.source}): {s.pages_per_booklet} pages per booklet.", "info")
        self.worker = threading.Thread(target=self.run_worker, daemon=True)
        self.worker.start()

    def stop(self):
        self.stop_event.set()
        self.btn_stop.configure(state="disabled")
        self.set_status(
            "STOPPING...",
            "Finishing current transfer and releasing the scanner.",
            C_WARN_SOFT, C_WARN_TEXT, C_WARN,
        )

    def run_worker(self):
        s, q = self.s, self.q
        batcher = None
        gen = None
        try:
            batcher = BookletBatcher(s)
            done_dir = None
            if s.source == "folder":
                done_dir = Path(s.watch_dir) / "_done"
                done_dir.mkdir(exist_ok=True)
                gen = folder_pages(s.watch_dir, self.stop_event)
            elif s.source == "sane":
                gen = sane_pages(self.stop_event, s)
            else:
                gen = twain_pages(
                    self.stop_event, s.dpi, duplex=s.sane_duplex,
                    device=s.twain_device, mode=s.sane_mode, page_size=s.page_size,
                )
            for path, img in gen:
                try:
                    ev = batcher.feed(img)
                finally:
                    if path is not None:
                        try:
                            shutil.move(str(path), str(done_dir / path.name))
                        except OSError:
                            pass
                q.put(("page", ev, batcher.saved, batcher.total_pages, img))
        except ScanError as e:
            q.put(("error", str(e), batcher.saved if batcher else 0,
                   batcher.total_pages if batcher else 0))
        except Exception as e:
            q.put(("crash", f"{type(e).__name__}: {e}"))
        else:
            n = batcher.abort_partial() if batcher else 0
            q.put(("stopped", n))
        finally:
            if gen is not None:
                gen.close()

    # ---------------------------------------------------------- UI event polling
    def poll(self):
        try:
            while True:
                self.handle(self.q.get_nowait())
        except queue.Empty:
            pass
        self.after(100, self.poll)

    def _update_preview(self, img, ev):
        self._last_bgr = img
        pw = max(200, self.prev_well.winfo_width() - 20)
        ph = max(260, self.prev_well.winfo_height() - 20)
        self._preview_img = to_ctk_image(img, pw, ph)
        self.preview_lbl.configure(text="", image=self._preview_img)

        badges = []
        if ev.get("rotated"):
            badges.append(f"Rotated {ev['rotated']}°")
        if ev.get("deskewed"):
            badges.append(f"Deskew {ev['deskewed']:+.1f}°")
        if badges:
            self.orient_badge.configure(
                text="  •  ".join(badges), fg_color=C_PRIMARY_SOFT, text_color=C_PRIMARY_TEXT,
            )
        else:
            self.orient_badge.configure(text="", fg_color="transparent")

    def handle(self, item):
        kind = item[0]
        n = max(1, self.s.pages_per_booklet)
        if kind == "page":
            _, ev, saved, total, img = item
            cnt = ev["count"]
            frac = min(1.0, cnt / n)
            self.kpi_student.configure(text=str(ev["student"]))
            self.kpi_page.configure(text=f"{cnt} / {n}")
            self.kpi_saved.configure(text=str(saved))
            self.kpi_total.configure(text=str(total))
            self.bar.set(frac)
            self.lbl_pct.configure(text=f"{int(round(frac * 100))}%")
            self._update_preview(img, ev)

            if ev.get("rotated"):
                self.say(f"Auto-rotated page {cnt} by {ev['rotated']}° CW", "info")
            if ev.get("deskewed"):
                self.say(f"Deskewed page {cnt} by {ev['deskewed']:+.1f}°", "info")
            for w in ev["warnings"]:
                self.say("! " + w, "warn")
            if "saved_as" in ev:
                self.say(f"Saved {ev['saved_as']} ({n} pages)", "ok")
                self.bar.set(0)
                self.lbl_pct.configure(text="0%")
        elif kind in ("error", "crash"):
            msg = item[1]
            hint = (
                "Partial pages saved to Errors folder. Fix the stack, then press START SCAN."
                if kind == "error"
                else "Check scanner connection / driver, then try again."
            )
            self.finish("STOPPED — ERROR", hint, C_ERR_SOFT, C_ERR_TEXT, C_ERR)
            self.say("ERROR: " + msg, "err")
            if kind == "error":
                self.say("Partial pages saved in Errors folder.", "warn")
            if winsound:
                winsound.Beep(1200, 600)
            else:
                self.bell()
            messagebox.showerror("Scan stopped", msg)
        elif kind == "stopped":
            partial = item[1]
            hint = (
                "Load answer booklets into the feeder and press START SCAN."
                if not partial
                else f"Stopped with {partial} partial page(s) moved to Errors folder — rescan that booklet."
            )
            self.finish("READY", hint, C_PRIMARY_SOFT, C_PRIMARY_TEXT, C_PRIMARY)
            self.say(
                "Stopped by user." if not partial else
                f"Stopped. {partial} pages of an unfinished booklet saved to Errors folder.",
                "warn" if partial else "info",
            )
        elif kind == "devices":
            self._detecting = False
            _, mode, devices, quiet = item
            if mode != self.vars["source"].get():
                return
            self.device_map = {}
            labels = []
            for dev_id, desc in devices:
                label = desc if mode == "twain" else dev_id
                self.device_map[label] = dev_id
                labels.append(label)
            self.dev_combo.configure(values=labels)
            if devices:
                saved_id = self.s.twain_device if mode == "twain" else self.s.sane_device
                cur_id = self._selected_device_id() or saved_id
                chosen_label = next(
                    (lbl for lbl, did in self.device_map.items() if did == cur_id),
                    labels[0],
                )
                self.dev_var.set(chosen_label)
                if mode == "twain":
                    self.s.twain_device = self.device_map[chosen_label]
                    summary = ", ".join(desc for _, desc in devices)
                else:
                    self.s.sane_device = self.device_map[chosen_label]
                    summary = ", ".join(f"{desc} ({dev_id})" for dev_id, desc in devices)
                self.say(f"Detected ({mode.upper()}): {summary}", "ok")
                if not quiet:
                    lines = "\n".join(
                        f"• {desc}" if mode == "twain" else f"• {desc} ({dev_id})"
                        for dev_id, desc in devices
                    )
                    messagebox.showinfo(
                        "Scanner detected",
                        f"Found {len(devices)} {mode.upper()} scanner(s):\n\n{lines}",
                        parent=self,
                    )
            else:
                msg = (
                    "No 64-bit or 32-bit TWAIN scanner detected. Check USB/power and driver installation."
                    if mode == "twain"
                    else "No USB scanner detected (SANE). Check cable and power."
                )
                self.say(msg, "warn")
                if not quiet:
                    messagebox.showwarning("Detect scanners", msg)
        elif kind == "sample_ok":
            p = item[1]
            self.sample_path = p
            self.finish(
                "READY",
                "Sample captured — adjust barcode areas, then press START SCAN.",
                C_PRIMARY_SOFT, C_PRIMARY_TEXT, C_PRIMARY,
            )
            self.say(f"Sample saved to {p}.", "ok")
            AreaPicker(
                self, self.s, p,
                on_save=lambda: (
                    self.s.save(CONFIG_PATH),
                    self._refresh_roi_summary(),
                    self.say("Barcode areas saved.", "ok"),
                    messagebox.showinfo(
                        "Barcode areas saved",
                        "Student and page-number barcode areas have been saved.",
                        parent=self,
                    ),
                ),
            )
        elif kind == "sample_err":
            self.finish(
                "READY",
                "Sample scan failed — check scanner and try again.",
                C_WARN_SOFT, C_WARN_TEXT, C_WARN,
            )
            self.say("Sample scan failed: " + item[1], "err")
            messagebox.showerror("Sample scan failed", item[1])

    def finish(self, text, hint, bg, fg, dot):
        self.set_status(text, hint, bg, fg, dot)
        self.btn_start.configure(state="normal")
        self.btn_stop.configure(state="disabled")
        self._set_sample_buttons_state("disabled" if self.vars["source"].get() == "folder" else "normal")
        self.kpi_page.configure(text=f"0 / {self.s.pages_per_booklet}")
        self.bar.set(0)
        self.lbl_pct.configure(text="0%")

    def on_close(self):
        self.stop_event.set()
        self.collect()
        self.destroy()


if __name__ == "__main__":
    App().mainloop()
