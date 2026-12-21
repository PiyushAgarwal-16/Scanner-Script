"""
scanner_app.py - Windows desktop app for batch-scanning answer booklets.
Run:  python scanner_app.py
"""
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from tkinter.scrolledtext import ScrolledText

import cv2
from PIL import Image, ImageTk

from scanner_core import (DPI_OPTIONS, FORMATS, PAGE_SIZES, SANE_MODES,
                          BookletBatcher, ScanError, Settings, barcode_rotation,
                          clean_student, find_scanimage, folder_pages, imread_any,
                          list_sane_devices, list_twain_devices, parse_pageno, read_all,
                          read_roi, sane_pages, scan_one_sample, twain_pages)

try:
    import winsound
except ImportError:          # not on Windows
    winsound = None

CONFIG_PATH = Path.home() / ".booklet_scanner.json"
UI_FONT = "Helvetica" if sys.platform == "darwin" else "Segoe UI"
MONO_FONT = "Menlo" if sys.platform == "darwin" else "Consolas"


def to_photo(bgr, max_w, max_h):
    rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
    im = Image.fromarray(rgb)
    im.thumbnail((max_w, max_h))
    return ImageTk.PhotoImage(im), im.size


# =================================================================== area picker
class AreaPicker(tk.Toplevel):
    """Draw the two barcode areas on a sample scan."""
    MAXW, MAXH = 880, 680

    def __init__(self, master, settings, image_path, on_save):
        super().__init__(master)
        self.title("Set barcode areas - drag a rectangle on the page")
        self.s, self.on_save = settings, on_save
        self.rois = {"student": list(settings.student_roi), "pageno": list(settings.pageno_roi)}
        self.target = tk.StringVar(value="student")
        self.start = None

        bar = ttk.Frame(self)
        bar.pack(fill="x", padx=8, pady=6)
        ttk.Radiobutton(bar, text="1. Student barcode area (red)", variable=self.target,
                        value="student").pack(side="left", padx=6)
        ttk.Radiobutton(bar, text="2. Page-number barcode area (blue)", variable=self.target,
                        value="pageno").pack(side="left", padx=6)
        ttk.Button(bar, text="Save areas", command=self.save).pack(side="right")
        ttk.Button(bar, text="Other image...", command=self.pick_image).pack(side="right", padx=6)

        self.canvas = tk.Canvas(self, cursor="cross", bg="#444")
        self.canvas.pack(padx=8, pady=(0, 8))
        self.canvas.bind("<ButtonPress-1>", self.press)
        self.canvas.bind("<B1-Motion>", self.drag)
        self.canvas.bind("<ButtonRelease-1>", self.release)
        self.load(image_path)
        self.transient(master)

    def pick_image(self):
        p = filedialog.askopenfilename(parent=self, title="Sample first page",
                                       filetypes=[("Images", "*.jpg *.jpeg *.png *.tif *.tiff *.bmp")])
        if p:
            self.load(p)

    def load(self, path):
        img = imread_any(path)
        if img is None:
            messagebox.showerror("Error", "Cannot open image", parent=self)
            return
        self.photo, (self.dw, self.dh) = to_photo(img, self.MAXW, self.MAXH)
        self.canvas.config(width=self.dw, height=self.dh)
        self.redraw()

    def redraw(self):
        self.canvas.delete("all")
        self.canvas.create_image(0, 0, image=self.photo, anchor="nw")
        for key, color in (("student", "red"), ("pageno", "blue")):
            x, y, w, h = self.rois[key]
            self.canvas.create_rectangle(x * self.dw, y * self.dh, (x + w) * self.dw,
                                         (y + h) * self.dh, outline=color, width=3)

    def press(self, e):
        self.start = (e.x, e.y)

    def drag(self, e):
        if not self.start:
            return
        x0, y0 = self.start
        x1, y1 = min(max(e.x, 0), self.dw), min(max(e.y, 0), self.dh)
        self.rois[self.target.get()] = [min(x0, x1) / self.dw, min(y0, y1) / self.dh,
                                        abs(x1 - x0) / self.dw, abs(y1 - y0) / self.dh]
        self.redraw()

    def release(self, e):
        self.start = None

    def save(self):
        self.s.student_roi, self.s.pageno_roi = self.rois["student"], self.rois["pageno"]
        self.on_save()
        self.destroy()


# =================================================================== main window
class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Answer Booklet Scanner")
        self.geometry("1180x760")
        self.s = Settings.load(CONFIG_PATH)
        self.q = queue.Queue()
        self.stop_event = threading.Event()
        self.worker = None
        self.sample_path = None
        self.vars = {}
        self.device_map = {}
        self._detecting = False
        self._build()
        self.after(100, self.poll)
        if self.s.source in ("sane", "twain"):
            self.after(200, lambda: self.detect_devices(quiet=True))
        self.protocol("WM_DELETE_WINDOW", self.on_close)

    # ---------------------------------------------------------- UI construction
    def _var(self, name, kind=tk.StringVar):
        v = kind(value=getattr(self.s, name))
        self.vars[name] = v
        return v

    def _row(self, parent, label, widget_factory, r):
        ttk.Label(parent, text=label).grid(row=r, column=0, sticky="w", pady=2)
        w = widget_factory(parent)
        w.grid(row=r, column=1, sticky="ew", pady=2, padx=(6, 0))
        return w

    def _folder_row(self, parent, label, name, r):
        ttk.Label(parent, text=label).grid(row=r, column=0, sticky="w", pady=2)
        f = ttk.Frame(parent)
        f.grid(row=r, column=1, sticky="ew", pady=2, padx=(6, 0))
        v = self._var(name)
        ttk.Entry(f, textvariable=v, width=28).pack(side="left", fill="x", expand=True)
        ttk.Button(f, text="...", width=3,
                   command=lambda: v.set(filedialog.askdirectory() or v.get())).pack(side="left")

    def _build(self):
        left = ttk.Frame(self, padding=10)
        left.pack(side="left", fill="y")
        right = ttk.Frame(self, padding=10)
        right.pack(side="left", fill="both", expand=True)

        # --- job
        job = ttk.LabelFrame(left, text="Job", padding=8)
        job.pack(fill="x")
        job.columnconfigure(1, weight=1)
        self._row(job, "Pages per booklet",
                  lambda p: ttk.Combobox(p, textvariable=self._var("pages_per_booklet", tk.IntVar),
                                         values=[16, 32, 40], width=6, state="readonly"), 0)
        ttk.Label(job, text="Scanner mode").grid(row=1, column=0, sticky="w")
        m = ttk.Frame(job)
        m.grid(row=1, column=1, sticky="w", padx=6)
        sv = self._var("source")
        ttk.Radiobutton(m, text="TWAIN", variable=sv, value="twain",
                        command=self.on_source_change).pack(side="left")
        rb_sane = ttk.Radiobutton(m, text="SANE (USB)", variable=sv, value="sane",
                                  command=self.on_source_change)
        rb_sane.pack(side="left", padx=6)
        if sys.platform == "win32" and not find_scanimage():
            rb_sane.config(state="disabled")
        ttk.Radiobutton(m, text="Watch folder", variable=sv, value="folder",
                        command=self.on_source_change).pack(side="left")
        self._folder_row(job, "Scanner saves to", "watch_dir", 2)
        self._folder_row(job, "Save PDFs to", "out_dir", 3)
        self._folder_row(job, "Error / partial to", "error_dir", 4)

        # --- direct scanner (TWAIN on Windows, SANE on macOS/Linux)
        sc = ttk.LabelFrame(left, text="Direct scanner (TWAIN / SANE / Ricoh fi-8170)", padding=8)
        sc.pack(fill="x", pady=(8, 0))
        sc.columnconfigure(1, weight=1)
        ttk.Label(sc, text="Device").grid(row=0, column=0, sticky="w", pady=2)
        df = ttk.Frame(sc)
        df.grid(row=0, column=1, sticky="ew", pady=2, padx=(6, 0))
        self.dev_var = tk.StringVar(
            value=self.s.twain_device if self.s.source == "twain" else self.s.sane_device
        )
        self.dev_combo = ttk.Combobox(df, textvariable=self.dev_var, width=22)
        self.dev_combo.pack(side="left", fill="x", expand=True)
        ttk.Button(df, text="Detect", width=6, command=self.detect_devices).pack(side="left", padx=(4, 0))
        opt_row = ttk.Frame(sc)
        opt_row.grid(row=1, column=0, columnspan=2, sticky="ew", pady=2)
        ttk.Label(opt_row, text="Size").pack(side="left")
        ttk.Combobox(opt_row, textvariable=self._var("page_size"), values=list(PAGE_SIZES),
                     width=6, state="readonly").pack(side="left", padx=(4, 8))
        ttk.Label(opt_row, text="Mode").pack(side="left")
        ttk.Combobox(opt_row, textvariable=self._var("sane_mode"), values=SANE_MODES,
                     width=7, state="readonly").pack(side="left", padx=(4, 8))
        ttk.Label(opt_row, text="DPI").pack(side="left")
        ttk.Combobox(opt_row, textvariable=self._var("dpi", tk.IntVar), values=DPI_OPTIONS,
                     width=5, state="readonly").pack(side="left", padx=(4, 0))
        chk_row = ttk.Frame(sc)
        chk_row.grid(row=2, column=0, columnspan=2, sticky="w", pady=(2, 0))
        ttk.Checkbutton(chk_row, text="Duplex",
                        variable=self._var("sane_duplex", tk.BooleanVar)).pack(side="left")
        ttk.Checkbutton(chk_row, text="Double-feed stop",
                        variable=self._var("double_feed_stop", tk.BooleanVar)).pack(side="left", padx=8)
        chk_row2 = ttk.Frame(sc)
        chk_row2.grid(row=3, column=0, columnspan=2, sticky="w", pady=(2, 0))
        ttk.Checkbutton(chk_row2, text="Auto-orient (rotate)",
                        variable=self._var("auto_orient", tk.BooleanVar)).pack(side="left")
        ttk.Checkbutton(chk_row2, text="Deskew",
                        variable=self._var("deskew", tk.BooleanVar)).pack(side="left", padx=8)

        # --- barcode
        bc = ttk.LabelFrame(left, text="Barcodes", padding=8)
        bc.pack(fill="x", pady=8)
        bc.columnconfigure(1, weight=1)
        self._row(bc, "Student type", lambda p: ttk.Combobox(
            p, textvariable=self._var("student_format"), values=FORMATS, width=12,
            state="readonly"), 0)
        self._row(bc, "Remove chars (regex)", lambda p: ttk.Entry(
            p, textvariable=self._var("student_remove_regex")), 1)
        self._row(bc, "Min. length", lambda p: ttk.Spinbox(
            p, from_=1, to=30, width=5, textvariable=self._var("student_min_len", tk.IntVar)), 2)
        self._row(bc, "Page-no type", lambda p: ttk.Combobox(
            p, textvariable=self._var("pageno_format"), values=FORMATS, width=12,
            state="readonly"), 3)
        self._row(bc, "Page-no regex", lambda p: ttk.Entry(
            p, textvariable=self._var("pageno_regex")), 4)
        ttk.Checkbutton(bc, text="Verify page numbers (1,2,3...)",
                        variable=self._var("check_page_numbers", tk.BooleanVar)).grid(
            row=5, column=0, columnspan=2, sticky="w")
        ttk.Checkbutton(bc, text="Stop if page-no barcode unreadable",
                        variable=self._var("strict_pageno", tk.BooleanVar)).grid(
            row=6, column=0, columnspan=2, sticky="w")

        tools = ttk.Frame(left)
        tools.pack(fill="x")
        self.btn_sample = ttk.Button(tools, text="Scan 1 sample page (for setup)",
                                     command=self.scan_sample)
        self.btn_sample.pack(fill="x", pady=2)
        ttk.Button(tools, text="Set barcode areas...", command=self.open_picker).pack(fill="x", pady=2)
        ttk.Button(tools, text="Test decode on an image...", command=self.test_decode).pack(fill="x", pady=2)
        if sys.platform == "win32":
            ttk.Button(tools, text="Check / Install Scanner Drivers...",
                       command=self.open_driver_helper).pack(fill="x", pady=2)

        self.btn_start = ttk.Button(left, text="START SCAN", command=self.start)
        self.btn_start.pack(fill="x", pady=(10, 2), ipady=8)
        self.btn_stop = ttk.Button(left, text="STOP", command=self.stop, state="disabled")
        self.btn_stop.pack(fill="x", ipady=4)

        # --- status
        self.status = tk.Label(right, text="READY", font=(UI_FONT, 20, "bold"),
                               bg="#e8f0fe", fg="#1a4fa0", pady=8)
        self.status.pack(fill="x")
        info = ttk.Frame(right)
        info.pack(fill="x", pady=8)
        self.lbl_student = ttk.Label(info, text="Student: -", font=(UI_FONT, 16))
        self.lbl_student.pack(anchor="w")
        self.lbl_page = ttk.Label(info, text="Page 0 / 0", font=(UI_FONT, 16))
        self.lbl_page.pack(anchor="w")
        self.bar = ttk.Progressbar(info, maximum=16)
        self.bar.pack(fill="x", pady=4)
        self.lbl_totals = ttk.Label(info, text="Booklets saved: 0     Pages scanned: 0")
        self.lbl_totals.pack(anchor="w")

        mid = ttk.Frame(right)
        mid.pack(fill="both", expand=True)
        self.preview = tk.Label(mid, bg="#333", width=34)
        self.preview.pack(side="left", fill="y", padx=(0, 8))
        self.log = ScrolledText(mid, height=10, state="disabled", font=(MONO_FONT, 10))
        self.log.pack(side="left", fill="both", expand=True)
        self.log.tag_config("err", foreground="#b00020")
        self.log.tag_config("ok", foreground="#0a7a2f")
        self.log.tag_config("warn", foreground="#b36b00")

    # ---------------------------------------------------------- helpers
    def say(self, msg, tag=None):
        self.log.config(state="normal")
        self.log.insert("end", msg + "\n", tag)
        self.log.see("end")
        self.log.config(state="disabled")

    def set_status(self, text, bg, fg):
        self.status.config(text=text, bg=bg, fg=fg)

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
        self.dev_combo["values"] = []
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
            self.say("Detecting TWAIN scanners (64-bit & 32-bit)...")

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
        self.say("Detecting USB scanners (SANE)...")

        def _work():
            self.q.put(("devices", "sane", list_sane_devices(), quiet))

        threading.Thread(target=_work, daemon=True).start()

    def _sample_dest_path(self):
        if self.s.out_dir and Path(self.s.out_dir).is_dir():
            return Path(self.s.out_dir) / "sample_page.png"
        docs = Path.home() / "Documents"
        if docs.is_dir():
            return docs / "AnswerBookletScanner_sample.png"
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
        self.btn_sample.config(state="disabled")
        self.btn_start.config(state="disabled")
        self.set_status("SCANNING SAMPLE...", "#e6f4ea", "#0a7a2f")
        sample_dest = self._sample_dest_path()
        self.say("Scanning 1 front-side sample sheet...")

        def _work():
            try:
                p = scan_one_sample(self.s, sample_dest)
                self.q.put(("sample_ok", str(p)))
            except Exception as e:
                self.q.put(("sample_err", f"{type(e).__name__}: {e}"))

        threading.Thread(target=_work, daemon=True).start()

    def open_driver_helper(self):
        base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
        candidates = [
            Path(sys.executable).resolve().parent / "windows" / "setup_drivers.ps1",
            base / "windows" / "setup_drivers.ps1",
            Path(__file__).resolve().parent / "windows" / "setup_drivers.ps1",
        ]
        script = next((p for p in candidates if p.is_file()), None)
        if script is None:
            messagebox.showerror(
                "Driver helper missing",
                "Could not find windows\\setup_drivers.ps1. See INSTRUCTIONS.md for driver download links.",
            )
            return
        try:
            subprocess.Popen(
                ["powershell.exe", "-ExecutionPolicy", "Bypass", "-NoExit", "-File", str(script)],
                creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0),
            )
        except OSError as e:
            messagebox.showerror("Error", f"Could not launch driver setup helper: {e}")

    def open_picker(self):
        self.collect()
        if not self.sample_path:
            self.sample_path = filedialog.askopenfilename(
                title="Pick a scanned FIRST page as sample",
                filetypes=[("Images", "*.jpg *.jpeg *.png *.tif *.tiff *.bmp")])
        if self.sample_path:
            AreaPicker(self, self.s, self.sample_path,
                       on_save=lambda: (self.s.save(CONFIG_PATH), self.say("Barcode areas saved.", "ok")))

    def test_decode(self):
        self.collect()
        p = filedialog.askopenfilename(
            title="Pick a scanned page", filetypes=[("Images", "*.jpg *.jpeg *.png *.tif *.tiff *.bmp")])
        if not p:
            return
        self.sample_path = p
        img = imread_any(p)
        if img is None:
            messagebox.showerror("Error", f"Cannot open image: {p}")
            return
        h, w = img.shape[:2]
        out = [f"Image: {Path(p).name}  ({w}x{h}px)\n", "=== ALL barcodes found anywhere on the page ==="]
        found = read_all(img, "Any")
        if not found:
            out.append("  none found - try a higher scan resolution (300 dpi) or better contrast.")
        for b in found:
            pos = b.position
            out.append(f"  type={b.format.name:<10} text={b.text!r}  at x={pos.top_left.x / w:.2f} "
                       f"y={pos.top_left.y / h:.2f}  rot={barcode_rotation(b)}°")
        raw = read_roi(img, self.s.student_roi, self.s.student_format)
        out += ["", "=== Student area ===",
                f"  raw text : {raw!r}", f"  file name: {clean_student(raw, self.s)!r}"]
        raw2 = read_roi(img, self.s.pageno_roi, self.s.pageno_format)
        out += ["", "=== Page-number area ===",
                f"  raw text : {raw2!r}", f"  page no. : {parse_pageno(raw2, self.s)!r}"]
        win = tk.Toplevel(self)
        win.title("Decode test")
        t = ScrolledText(win, width=90, height=24, font=(MONO_FONT, 10))
        t.pack(padx=8, pady=8)
        t.insert("end", "\n".join(out))
        t.config(state="disabled")

    # ---------------------------------------------------------- scanning control
    def start(self):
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
        self.bar.config(maximum=s.pages_per_booklet)
        self.btn_start.config(state="disabled")
        self.btn_sample.config(state="disabled")
        self.btn_stop.config(state="normal")
        self.set_status("SCANNING...", "#e6f4ea", "#0a7a2f")
        self.say(f"--- Started ({s.source}): {s.pages_per_booklet} pages per booklet ---")
        self.worker = threading.Thread(target=self.run_worker, daemon=True)
        self.worker.start()

    def stop(self):
        self.stop_event.set()
        self.btn_stop.config(state="disabled")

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
        except Exception as e:                      # driver errors, disk full, etc.
            q.put(("crash", f"{type(e).__name__}: {e}"))
        else:
            n = batcher.abort_partial() if batcher else 0
            q.put(("stopped", n))
        finally:
            if gen is not None:
                gen.close()

    # ---------------------------------------------------------- UI updates from the worker
    def poll(self):
        try:
            while True:
                self.handle(self.q.get_nowait())
        except queue.Empty:
            pass
        self.after(100, self.poll)

    def handle(self, item):
        kind = item[0]
        n = self.s.pages_per_booklet
        if kind == "page":
            _, ev, saved, total, img = item
            self.lbl_student.config(text=f"Student: {ev['student']}")
            self.lbl_page.config(text=f"Page {ev['count']} / {n}")
            self.bar.config(value=ev["count"])
            self.lbl_totals.config(text=f"Booklets saved: {saved}     Pages scanned: {total}")
            photo, _ = to_photo(img, 260, 460)
            self.preview.config(image=photo, width=0)
            self.preview.image = photo
            if ev.get("rotated"):
                self.say(f"  auto-rotated page {ev['count']} by {ev['rotated']}° CW")
            if ev.get("deskewed"):
                self.say(f"  deskewed page {ev['count']} by {ev['deskewed']:+.1f}°")
            for w in ev["warnings"]:
                self.say("  ! " + w, "warn")
            if "saved_as" in ev:
                self.say(f"OK  {ev['saved_as']}  ({n} pages)", "ok")
                self.bar.config(value=0)
        elif kind in ("error", "crash"):
            msg = item[1]
            self.finish("STOPPED - ERROR", "#fdecea", "#b00020")
            self.say("ERROR: " + msg, "err")
            if kind == "error":
                self.say("Partial pages saved in the error folder. Fix the stack, then press START.", "warn")
            if winsound:
                winsound.Beep(1200, 600)
            else:
                self.bell()
            messagebox.showerror("Scan stopped", msg)
        elif kind == "stopped":
            self.finish("READY", "#e8f0fe", "#1a4fa0")
            self.say("Stopped by user." if not item[1] else
                     f"Stopped. {item[1]} pages of an unfinished booklet were put in the error folder - rescan it.",
                     "warn")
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
            self.dev_combo["values"] = labels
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
                self.say(f"Detected scanner ({mode.upper()}): {summary}", "ok")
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
            self.finish("READY", "#e8f0fe", "#1a4fa0")
            self.say(f"Sample saved to {p}. Opening barcode area picker...", "ok")
            AreaPicker(self, self.s, p,
                       on_save=lambda: (self.s.save(CONFIG_PATH), self.say("Barcode areas saved.", "ok")))
        elif kind == "sample_err":
            self.finish("READY", "#e8f0fe", "#1a4fa0")
            self.say("Sample scan failed: " + item[1], "err")
            messagebox.showerror("Sample scan failed", item[1])

    def finish(self, text, bg, fg):
        self.set_status(text, bg, fg)
        self.btn_start.config(state="normal")
        self.btn_sample.config(state="normal")
        self.btn_stop.config(state="disabled")
        self.lbl_page.config(text=f"Page 0 / {self.s.pages_per_booklet}")
        self.bar.config(value=0)

    def on_close(self):
        self.stop_event.set()
        self.collect()
        self.destroy()


if __name__ == "__main__":
    App().mainloop()
