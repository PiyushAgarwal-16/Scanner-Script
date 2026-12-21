"""
twain_bridge_x86.py - 32-bit TWAIN helper process (stdlib + pytwain only).

Allows the 64-bit AnswerBookletScanner.exe on Windows to talk directly to
32-bit TWAIN drivers in C:\\Windows\\twain_32\\ (including Ricoh/Fujitsu
PaperStream IP (TWAIN) "Fjicube" and most Epson/Canon/Brother TWAIN drivers).

CLI:
    twain_bridge_x86.exe --list
    twain_bridge_x86.exe --scan --out-dir DIR [--source NAME] [--dpi 200] [--duplex 1]

Stdout protocol for --scan:
    PAGE <path-to-bmp>
    DONE <count>
    ERR <message>
Send "STOP\\n" on stdin to cancel scanning cleanly.
"""
import argparse
import json
import os
import sys
import threading
from pathlib import Path


def _open_sm(twain):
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
                return twain.SourceManager(0)
            if os.path.exists(dll):
                return twain.SourceManager(0, dsm_name=dll)
        except Exception as e:
            errors.append(f"{dll or 'default'}: {e}")
    raise RuntimeError("Could not open 32-bit TWAIN DSM. Tried: " + " | ".join(errors))


def _list_sources(twain):
    names = []
    seen = set()
    # Check both TWAIN 2.x DSM (twaindsm.dll) and legacy TWAIN_32.dll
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
            raw = getattr(sm, "source_list", None)
            if raw is None:
                raw = sm.GetSourceList()
            for item in raw or []:
                s = str(item).strip()
                if s and s not in seen:
                    seen.add(s)
                    names.append(s)
        except Exception:
            pass
        finally:
            if sm is not None:
                try:
                    sm.close()
                except Exception:
                    pass
    names.sort(key=lambda n: (0 if "fi-8170" in n.lower() else 1, n.lower()))
    return names


def _free_handle(twain, handle):
    for fn_name in ("global_handle_free", "GlobalHandleFree"):
        fn = getattr(twain, fn_name, None)
        if fn is not None:
            try:
                fn(handle)
            except Exception:
                pass
            return


def _scan(twain, source_name, dpi, duplex, out_dir, max_pages=0):
    stop_event = threading.Event()

    def _watch_stdin():
        try:
            for line in sys.stdin:
                if line.strip().upper() == "STOP":
                    stop_event.set()
                    return
        except Exception:
            pass

    threading.Thread(target=_watch_stdin, daemon=True).start()

    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)

    sm = _open_sm(twain)
    ss = None
    count = 0
    try:
        ss = sm.open_source(source_name) if source_name else sm.open_source()
        if ss is None:
            raise RuntimeError(
                f"Could not open 32-bit TWAIN source {source_name!r}. "
                "Verify the scanner is connected and powered on."
            )
        for cap, typ, val in [
            (twain.CAP_FEEDERENABLED, twain.TWTY_BOOL, True),
            (twain.CAP_DUPLEXENABLED, twain.TWTY_BOOL, bool(duplex)),
            (twain.ICAP_XRESOLUTION, twain.TWTY_FIX32, float(dpi)),
            (twain.ICAP_YRESOLUTION, twain.TWTY_FIX32, float(dpi)),
        ]:
            try:
                ss.set_capability(cap, typ, val)
            except Exception:
                pass
        ss.request_acquire(False, False)
        while not stop_event.is_set():
            if not ss.get_image_info():
                break
            handle, more = ss.xfer_image_natively()
            try:
                bmp = twain.dib_to_bm_file(handle)
            finally:
                _free_handle(twain, handle)
            count += 1
            final_path = out / f"page_{count:05d}.bmp"
            tmp_path = out / f"page_{count:05d}.tmp"
            tmp_path.write_bytes(bmp)
            os.replace(str(tmp_path), str(final_path))
            print(f"PAGE {final_path}", flush=True)
            if max_pages and count >= max_pages:
                break
            if not more:
                break
    finally:
        if ss is not None:
            try:
                ss.cancel_pending_transfers()
            except Exception:
                pass
            try:
                ss.close()
            except Exception:
                pass
        try:
            sm.close()
        except Exception:
            pass
    print(f"DONE {count}", flush=True)


def main():
    parser = argparse.ArgumentParser(description="32-bit TWAIN bridge helper")
    parser.add_argument("--list", action="store_true", help="Print JSON list of 32-bit TWAIN sources")
    parser.add_argument("--scan", action="store_true", help="Acquire pages from a 32-bit TWAIN source")
    parser.add_argument("--source", default="", help="Exact TWAIN source product name")
    parser.add_argument("--dpi", type=int, default=200)
    parser.add_argument("--duplex", type=int, default=1)
    parser.add_argument("--out-dir", default="")
    parser.add_argument("--max-pages", type=int, default=0)
    args = parser.parse_args()

    try:
        import twain
    except Exception as e:
        if args.list:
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
            _scan(twain, args.source.strip(), args.dpi, bool(args.duplex), args.out_dir, args.max_pages)
            return 0
        parser.print_help()
        return 2
    except Exception as e:
        print(f"ERR {type(e).__name__}: {e}", flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
