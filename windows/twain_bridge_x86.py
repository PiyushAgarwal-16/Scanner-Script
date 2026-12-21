"""
twain_bridge_x86.py - 32-bit TWAIN helper process (stdlib + pytwain only).

Allows the 64-bit AnswerBookletScanner.exe on Windows to talk directly to
32-bit TWAIN drivers in C:\\Windows\\twain_32\\ (including Ricoh/Fujitsu
PaperStream IP (TWAIN) "Fjicube" and most Epson/Canon/Brother TWAIN drivers).

Can also be run standalone from 32-bit Python to test scanners without building an EXE:
    py -3-32 windows\\twain_bridge_x86.py --list
    py -3-32 windows\\twain_bridge_x86.py --scan --source "PaperStream IP fi-8170" --out-dir test_scans --max-pages 1 --verbose

Stdout protocol for --scan:
    PAGE <path-to-bmp>
    DONE <count>
    ERR <message>
Send "STOP\\n" on stdin to cancel scanning cleanly.
"""
import argparse
import ctypes as ct
import json
import os
import struct
import sys
import tempfile
import threading
import traceback
from pathlib import Path

WM_QUIT = 0x0012
_BITNESS_DPI_DEFAULT = 200


def _reconfigure_utf8():
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def _create_hidden_window():
    """Create a real Win32 HWND on the current thread (required by many TWAIN drivers)."""
    if sys.platform != "win32":
        return 0
    user32 = ct.windll.user32
    user32.CreateWindowExW.restype = ct.c_void_p
    hwnd = user32.CreateWindowExW(
        0, "STATIC", "BookletScannerTWAIN", 0,
        0, 0, 0, 0, 0, 0, 0, 0,
    )
    return int(hwnd or 0)


def _destroy_window(hwnd):
    if sys.platform == "win32" and hwnd:
        try:
            ct.windll.user32.DestroyWindow(ct.c_void_p(hwnd))
        except Exception:
            pass


def _open_sm(twain, parent_hwnd=0):
    win = os.environ.get("WINDIR", r"C:\Windows")
    candidates = [
        os.path.join(win, "SysWOW64", "twaindsm.dll"),
        os.path.join(win, "System32", "twaindsm.dll"),
        None,  # Windows default TWAIN_32.dll
    ]
    errors = []
    for dll in candidates:
        try:
            if dll is None:
                return twain.SourceManager(parent_hwnd)
            if os.path.exists(dll):
                return twain.SourceManager(parent_hwnd, dsm_name=dll)
        except Exception as e:
            errors.append(f"{dll or 'default'}: {e}")
    raise RuntimeError("Could not open 32-bit TWAIN DSM. Tried: " + " | ".join(errors))


def _list_sources(twain):
    names = []
    seen = set()
    win = os.environ.get("WINDIR", r"C:\Windows")
    candidates = [
        os.path.join(win, "SysWOW64", "twaindsm.dll"),
        os.path.join(win, "System32", "twaindsm.dll"),
        None,
    ]
    for dll in candidates:
        sm = None
        try:
            if dll is not None and not os.path.exists(dll):
                continue
            sm = twain.SourceManager(0) if dll is None else twain.SourceManager(0, dsm_name=dll)
            for item in sm.source_list:
                s = str(item).strip()
                if s and s not in seen:
                    seen.add(s)
                    names.append(s)
        except Exception as e:
            print(f"[list] skipped {dll or 'default'}: {e}", file=sys.stderr, flush=True)
        finally:
            if sm is not None:
                try:
                    sm.close()
                except Exception:
                    pass
    names.sort(key=lambda n: (0 if "fi-8170" in n.lower() else 1, n.lower()))
    return names


def _dib_bytes_to_bmp(dib_bytes):
    """Convert raw DIB bytes to a BMP file, fixing palette offset when biClrUsed == 0."""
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


def _read_dib_handle(twain, ss, handle):
    """Read raw DIB bytes from a TWAIN 1.x or 2.x native image handle."""
    ptr = ss._lock(handle)
    try:
        size = 0
        try:
            size = int(twain.windows.GlobalSize(handle))
        except Exception:
            size = 0
        if size <= 0:
            hdr = ct.string_at(ptr, 40)
            (
                bi_size, bi_w, bi_h, _planes, bi_bpp,
                bi_comp, bi_img, _xp, _yp, bi_clr, _imp,
            ) = struct.unpack_from("<IiiHHIIiiII", hdr, 0)
            pal = bi_clr if bi_clr else ((1 << bi_bpp) if bi_bpp <= 8 else 0)
            masks = 12 if (bi_size == 40 and bi_comp == 3) else 0
            if bi_img <= 0:
                stride = ((bi_w * bi_bpp + 31) // 32) * 4
                bi_img = stride * abs(bi_h)
            size = bi_size + pal * 4 + masks + bi_img
        return ct.string_at(ptr, size)
    finally:
        ss._unlock(handle)


def _configure_source(twain, ss, dpi, duplex, mode, page_size, verbose=False):
    def _try_set(name, cap, typ, val):
        try:
            ss.set_capability(cap, typ, val)
            if verbose:
                print(f"[cap] {name}={val!r} OK", file=sys.stderr, flush=True)
        except twain.exceptions.CheckStatus:
            if verbose:
                print(f"[cap] {name}={val!r} OK (clamped)", file=sys.stderr, flush=True)
        except Exception as e:
            if verbose:
                print(f"[cap] {name}={val!r} skipped: {type(e).__name__}: {e}",
                      file=sys.stderr, flush=True)

    # Set inches BEFORE resolution so DPI isn't interpreted as dots/cm.
    _try_set("ICAP_UNITS", twain.ICAP_UNITS, twain.TWTY_UINT16, twain.TWUN_INCHES)
    _try_set("CAP_FEEDERENABLED", twain.CAP_FEEDERENABLED, twain.TWTY_BOOL, True)
    _try_set("CAP_AUTOFEED", twain.CAP_AUTOFEED, twain.TWTY_BOOL, True)
    _try_set("CAP_XFERCOUNT", twain.CAP_XFERCOUNT, twain.TWTY_INT16, -1)
    _try_set("CAP_DUPLEXENABLED", twain.CAP_DUPLEXENABLED, twain.TWTY_BOOL, bool(duplex))

    pixel_map = {
        "color": twain.TWPT_RGB,
        "gray": twain.TWPT_GRAY,
        "lineart": twain.TWPT_BW,
    }
    pt = pixel_map.get((mode or "Color").strip().lower())
    if pt is not None:
        _try_set("ICAP_PIXELTYPE", twain.ICAP_PIXELTYPE, twain.TWTY_UINT16, pt)

    size_map = {
        "a4": twain.TWSS_A4,
        "letter": twain.TWSS_USLETTER,
        "legal": twain.TWSS_USLEGAL,
        "auto": twain.TWSS_NONE,
    }
    sz = size_map.get((page_size or "A4").strip().lower())
    if sz is not None:
        _try_set("ICAP_SUPPORTEDSIZES", twain.ICAP_SUPPORTEDSIZES, twain.TWTY_UINT16, sz)

    _try_set("ICAP_XRESOLUTION", twain.ICAP_XRESOLUTION, twain.TWTY_FIX32, float(dpi))
    _try_set("ICAP_YRESOLUTION", twain.ICAP_YRESOLUTION, twain.TWTY_FIX32, float(dpi))


def _supports_file_xfer(twain, ss):
    try:
        res = ss.get_capability(twain.ICAP_XFERMECH)
        if isinstance(res, tuple) and len(res) == 2 and isinstance(res[1], tuple) and len(res[1]) == 3:
            mechs = res[1][2]
            return twain.TWSX_FILE in mechs
        if isinstance(res, tuple) and len(res) == 2 and isinstance(res[1], list):
            return twain.TWSX_FILE in res[1]
    except Exception:
        pass
    return False


def _scan(twain, source_name, dpi, duplex, out_dir, mode="Color", page_size="A4",
          max_pages=0, verbose=False):
    stop_event = threading.Event()
    scan_thread_id = ct.windll.kernel32.GetCurrentThreadId() if sys.platform == "win32" else 0

    def _watch_stdin():
        try:
            for line in sys.stdin:
                if line.strip().upper() == "STOP":
                    stop_event.set()
                    if sys.platform == "win32" and scan_thread_id:
                        try:
                            ct.windll.user32.PostThreadMessageW(scan_thread_id, WM_QUIT, 0, 0)
                        except Exception:
                            pass
                    return
        except Exception:
            pass

    threading.Thread(target=_watch_stdin, daemon=True).start()

    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)

    hwnd = _create_hidden_window()
    sm = None
    ss = None
    count = 0
    try:
        sm = _open_sm(twain, parent_hwnd=hwnd)
        ss = sm.open_source(source_name) if source_name else sm.open_source()
        if ss is None:
            raise RuntimeError(
                f"Could not open 32-bit TWAIN source {source_name!r}. "
                "Verify the scanner is connected and powered on."
            )
        if verbose:
            print(f"[open] source={ss.name!r} twain2={ss.is_twain2()} hwnd={hwnd}",
                  file=sys.stderr, flush=True)

        _configure_source(twain, ss, dpi, duplex, mode, page_size, verbose=verbose)

        use_file = _supports_file_xfer(twain, ss)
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
        if verbose:
            print(f"[xfer] mode={'FILE' if use_file else 'NATIVE'}", file=sys.stderr, flush=True)

        def _transfer_all():
            nonlocal count
            more = -1
            while more and not stop_event.is_set():
                if use_file:
                    fd, tmp_name = tempfile.mkstemp(prefix="tw_", suffix=".bmp", dir=str(out))
                    os.close(fd)
                    try:
                        ss.file_xfer_params = (tmp_name, twain.TWFF_BMP)
                        try:
                            more = ss.xfer_image_by_file()
                        except twain.exceptions.DSTransferCancelled:
                            break
                        if not os.path.isfile(tmp_name) or os.path.getsize(tmp_name) == 0:
                            break
                        count += 1
                        final_path = out / f"page_{count:05d}.bmp"
                        os.replace(tmp_name, str(final_path))
                    except Exception:
                        try:
                            os.unlink(tmp_name)
                        except OSError:
                            pass
                        raise
                else:
                    try:
                        handle, more = ss.xfer_image_natively()
                    except twain.exceptions.DSTransferCancelled:
                        break
                    try:
                        dib = _read_dib_handle(twain, ss, handle)
                    finally:
                        try:
                            ss._free(handle)
                        except Exception:
                            pass
                    bmp = _dib_bytes_to_bmp(dib)
                    count += 1
                    final_path = out / f"page_{count:05d}.bmp"
                    tmp_path = out / f"page_{count:05d}.tmp"
                    tmp_path.write_bytes(bmp)
                    os.replace(str(tmp_path), str(final_path))

                print(f"PAGE {final_path}", flush=True)
                if max_pages and count >= max_pages:
                    if more:
                        try:
                            ss._end_all_xfers()
                        except Exception:
                            pass
                    break
            if stop_event.is_set() and getattr(ss, "_state", "") == "ready":
                try:
                    ss._end_all_xfers()
                except Exception:
                    pass

        ss.request_acquire(False, False)
        if verbose:
            print("[loop] waiting for MSG_XFERREADY...", file=sys.stderr, flush=True)

        msg = twain.structs.MSG()
        done = False
        while not done and not stop_event.is_set():
            if not twain.windows.GetMessage(ct.byref(msg), 0, 0, 0):
                # WM_QUIT (e.g. STOP requested)
                break
            rc, event = ss._process_event(msg)
            if event == twain.MSG_XFERREADY:
                if verbose:
                    print("[loop] MSG_XFERREADY", file=sys.stderr, flush=True)
                _transfer_all()
                done = True
            elif event in (twain.MSG_CLOSEDSREQ, twain.MSG_CLOSEDSOK):
                if verbose:
                    print(f"[loop] close event {event}", file=sys.stderr, flush=True)
                done = True
            if rc == twain.TWRC_NOTDSEVENT:
                twain.windows.TranslateMessage(ct.byref(msg))
                twain.windows.DispatchMessage(ct.byref(msg))
    finally:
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
        _destroy_window(hwnd)

    print(f"DONE {count}", flush=True)


def main():
    _reconfigure_utf8()
    parser = argparse.ArgumentParser(description="32-bit TWAIN bridge helper")
    parser.add_argument("--list", action="store_true", help="Print JSON list of 32-bit TWAIN sources")
    parser.add_argument("--scan", action="store_true", help="Acquire pages from a 32-bit TWAIN source")
    parser.add_argument("--source", default="", help="Exact TWAIN source product name")
    parser.add_argument("--dpi", type=int, default=_BITNESS_DPI_DEFAULT)
    parser.add_argument("--duplex", type=int, default=1)
    parser.add_argument("--mode", default="Color", help="Color, Gray, or Lineart")
    parser.add_argument("--page-size", default="A4", help="A4, Letter, Legal, or Auto")
    parser.add_argument("--out-dir", default="")
    parser.add_argument("--max-pages", type=int, default=0)
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args()

    try:
        import twain
    except Exception as e:
        if args.list:
            print(f"[import] pytwain unavailable: {e}", file=sys.stderr, flush=True)
            print("[]", flush=True)
            return 0
        print(f"ERR Failed to import pytwain: {e}", flush=True)
        return 1

    try:
        if args.list:
            print(json.dumps(_list_sources(twain)), flush=True)
            return 0
        if args.scan:
            if not args.out_dir:
                raise RuntimeError("--out-dir is required for --scan")
            _scan(
                twain,
                args.source.strip(),
                args.dpi,
                bool(args.duplex),
                args.out_dir,
                mode=args.mode,
                page_size=args.page_size,
                max_pages=args.max_pages,
                verbose=args.verbose,
            )
            return 0
        parser.print_help()
        return 2
    except Exception as e:
        if args.verbose:
            traceback.print_exc(file=sys.stderr)
        print(f"ERR {type(e).__name__}: {e}", flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
