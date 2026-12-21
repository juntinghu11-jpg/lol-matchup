"""Helper entry for the desktop shell (app/): runs live.py without opening any browser.

  helper_main.py [--port N] [--parent-pid PID] [--exit-on-stdin-eof] [--access-log FILE] [live.py options]

  - Picks the first free port from N (default 8766) up to N+9 and prints exactly one line on stdout,
    "READY <port>", once the server is bound. Nothing else is ever written to stdout; the log goes to
    %LOCALAPPDATA%\\lol-matchup\\helper.log (stderr too).
  - --parent-pid PID: stop when that process no longer exists (polled every 2 s; a process that does not
    exist at start means: exit at once, no READY). This keeps the helper from outliving a crashed shell.
  - --exit-on-stdin-eof: stop when stdin is closed. The shell closes the pipe on a normal exit, so the
    helper (and a PyInstaller one-file bootloader around it) shuts down cleanly and removes its temp folder.
  - --access-log FILE: debugging only, off by default: one line "METHOD /path" per request (no query,
    no headers) appended to FILE.
  All other options (--demo, --page, --local-data, --lockfile, ...) go to live.main unchanged.
Standard library only.
"""
import argparse
import hashlib
import os
import sys
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

HERE = Path(__file__).resolve().parent
DEFAULT_PORT = 8766
PORT_TRIES = 10
PARENT_POLL = 2.0


def parent_checker(pid, platform=None):
    """-> (alive, close). alive() is False once process <pid> is gone; a pid that does not exist at the
    start gives alive() == False at once. On Windows the process handle is opened once, so a reused pid
    cannot fool a later check."""
    platform = sys.platform if platform is None else platform
    if platform != "win32":
        def alive():
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return False
            except PermissionError:
                return True
            return True
        return alive, lambda: None
    import ctypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenProcess.restype = ctypes.c_void_p
    k32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
    k32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    k32.CloseHandle.argtypes = [ctypes.c_void_p]
    handle = k32.OpenProcess(0x00100000, False, pid)          # SYNCHRONIZE
    if not handle:
        if ctypes.get_last_error() == 87:                      # ERROR_INVALID_PARAMETER: no such process
            return (lambda: False), (lambda: None)
        return (lambda: True), (lambda: None)                  # cannot be watched; never kill on a guess

    def alive():
        return k32.WaitForSingleObject(handle, 0) == 0x102     # WAIT_TIMEOUT: still running
    return alive, lambda: k32.CloseHandle(handle)


def parse_args(argv):
    ap = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    ap.add_argument("--parent-pid", type=int)
    ap.add_argument("--exit-on-stdin-eof", action="store_true")
    ap.add_argument("--access-log")
    return ap.parse_known_args(argv)


def build_stamp(frozen, meipass):
    """Build time written into the exe by app/build-helper.ps1, or 'source' when run from a checkout."""
    if frozen and meipass:
        try:
            return (Path(meipass) / "build-info.txt").read_text(encoding="utf-8").strip() or "unknown"
        except OSError:
            return "unknown"
    return "source"


def page_stamp(site_dir, argv):
    """'<file> sha256=<12 hex> <bytes> bytes' of the page the helper will serve (from --page, default
    index.html). Goes to the log only, never into a response."""
    pre = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    pre.add_argument("--page", default="index.html")
    name = pre.parse_known_args(argv)[0].page
    try:
        data = (Path(site_dir) / name).read_bytes()
    except OSError:
        return "%s missing" % name
    return "%s sha256=%s %d bytes" % (name, hashlib.sha256(data).hexdigest()[:12], len(data))


def watch_parent(alive, server_box, stop, poll=PARENT_POLL, sleep=time.sleep):
    """Thread body: when the parent is gone, ask the server to stop (once it exists)."""
    while not stop.is_set():
        if not alive():
            stop.set()
            break
        sleep(poll)
    server = server_box.get("server")
    if server is not None and stop.is_set():
        server.shutdown()


def run(argv, out=None):
    out = sys.stdout if out is None else out
    if str(HERE) not in sys.path:
        sys.path.insert(0, str(HERE))
    import app
    own, rest = parse_args(argv)
    applog = app.AppLog(app.data_dir() / "helper.log")
    sys.stdout = sys.stderr = applog.file         # stdout belongs to the READY line only
    applog("helper start")
    alive, close_parent = (lambda: True), (lambda: None)
    if own.parent_pid is not None:
        alive, close_parent = parent_checker(own.parent_pid)
        if not alive():
            applog("parent process %d does not exist; exiting" % own.parent_pid)
            return 0
    import live
    live.log = lambda msg: applog(msg)
    live.SITE_DIR = app.resolve_site_dir(bool(getattr(sys, "frozen", False)), getattr(sys, "_MEIPASS", None), HERE)

    frozen = bool(getattr(sys, "frozen", False))
    applog("page %s; helper built %s" % (page_stamp(live.SITE_DIR, rest), build_stamp(frozen, getattr(sys, "_MEIPASS", None))))

    class _Exclusive(live.ThreadingHTTPServer):
        allow_reuse_address = False      # Windows: SO_REUSEADDR would let a second server share a busy port
    live.ThreadingHTTPServer = _Exclusive

    if own.access_log:
        real_make = live.make_handler

        def make_handler(*a, **k):
            base = real_make(*a, **k)

            class Logged(base):
                def log_message(self, fmt, *args):
                    try:
                        method, target = args[0].split()[:2]
                        with open(own.access_log, "a", encoding="utf-8") as f:
                            f.write("%s %s\n" % (method, urlsplit(target).path))
                    except Exception:
                        pass
            return Logged
        live.make_handler = make_handler

    box, stop = {}, threading.Event()

    def on_ready(url, server):
        box["server"] = server
        print("READY %d" % server.server_port, file=out, flush=True)
        applog("ready on port %d" % server.server_port)
        if own.parent_pid is not None:
            threading.Thread(target=watch_parent, args=(alive, box, stop), daemon=True).start()
        if own.exit_on_stdin_eof:
            def eof():
                try:
                    sys.__stdin__.buffer.read()
                except Exception:
                    pass
                stop.set()
                server.shutdown()
            threading.Thread(target=eof, daemon=True).start()

    code = 1
    try:
        for port in range(own.port, own.port + PORT_TRIES):
            try:
                live.main(rest + ["--port", str(port)], on_ready=on_ready)
                code = 0
                break
            except live.PortBusy:
                applog("port %d busy" % port)
        else:
            applog("no free port in %d..%d" % (own.port, own.port + PORT_TRIES - 1))
    finally:
        close_parent()
        applog("helper stop")
    return code


def main(argv=None):
    try:
        return run(sys.argv[1:] if argv is None else argv, out=sys.stdout)
    except SystemExit as e:
        return e.code if isinstance(e.code, int) else 1
    except Exception:
        import traceback
        sys.stderr.write(traceback.format_exc())
        return 1


if __name__ == "__main__":
    sys.exit(main())
