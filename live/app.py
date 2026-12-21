"""Desktop app wrapper for the local companion (live.py): own window, no console.

Starts the helper in this process and shows its page in a chromeless Edge/Chrome window
(--app mode, with a private browser profile). When that window is closed the helper stops
and this program exits. Standard library only; Windows first.

  pythonw app.py                       (live/start-app.bat does this)
  pythonw app.py --demo --local-data --port 8791

Options passed to the helper: --port, --demo, --local-data, --page, --lockfile.

Files (all under %LOCALAPPDATA%\\lol-matchup):  app.log, app-profile\\ (default port), app-profile-<port>\\
The helper itself keeps its reference store in %LOCALAPPDATA%\\lol-matchup-review.
Nothing here logs requests, headers or lockfile contents.

LOLMATCHUP_SMOKE=1 is a build check only: no window is opened and no single-instance
handoff happens; the program serves, checks that /draft and / answer, and exits (0 = fine).
"""
import argparse
import json
import os
import subprocess
import sys
import threading
import time
import traceback
import urllib.request
import webbrowser
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEFAULT_PORT = 8766
APP_DIR_NAME = "lol-matchup"
LOG_LIMIT = 1_000_000
WINDOW_SIZE = "1600,1000"
EARLY_EXIT = 5.0           # a browser process that ends sooner than this probably handed off to another one
FIRST_BEAT = 30.0          # fallback: wait this long for the page to start polling /draft
IDLE_LIMIT = 150.0         # no /draft request for this long (after at least one) means the window is gone;
                           # a hidden page is throttled to about one timer a minute, this is 2.5 times that
RESUME_GAP = 10.0          # our own loop was not scheduled for this long: the PC slept; give the page time
SMOKE_TIMEOUT = 30.0
_BEAT = [None]           # monotonic time of the last /draft request served in this process
APP_PATHS = r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths" + "\\"


# ---------- folders and log ----------

def data_dir(environ=None, platform=None):
    environ = os.environ if environ is None else environ
    platform = sys.platform if platform is None else platform
    if platform == "win32" and environ.get("LOCALAPPDATA"):
        base = Path(environ["LOCALAPPDATA"])
    else:
        base = Path(environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")
    return base / APP_DIR_NAME


def truncate_log(path, limit=LOG_LIMIT):
    """Start over when the log has grown past the limit. Returns True if it was truncated."""
    try:
        if Path(path).stat().st_size > limit:
            open(path, "w", encoding="utf-8").close()
            return True
    except OSError:
        pass
    return False


class AppLog:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        truncate_log(self.path)
        self.file = open(self.path, "a", encoding="utf-8", errors="replace", buffering=1)
        self.lock = threading.Lock()

    def __call__(self, msg):
        line = "%s %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg)
        with self.lock:
            try:
                self.file.write(line)
            except (OSError, ValueError):
                pass


def redirect_output(applog):
    """A windowed build has no stdout/stderr (None); anything printed would crash or vanish."""
    sys.stdout = sys.stderr = applog.file


# ---------- browser ----------

def registry_path(winreg, exe):
    """Default value of App Paths\\<exe> in HKLM then HKCU, both registry views. Read only."""
    views = [0]
    for name in ("KEY_WOW64_64KEY", "KEY_WOW64_32KEY"):
        views.append(getattr(winreg, name, 0))
    for hive_name in ("HKEY_LOCAL_MACHINE", "HKEY_CURRENT_USER"):
        hive = getattr(winreg, hive_name)
        for view in views:
            try:
                with winreg.OpenKey(hive, APP_PATHS + exe, 0, winreg.KEY_READ | view) as key:
                    value, _ = winreg.QueryValueEx(key, "")
            except OSError:
                continue
            if isinstance(value, str) and value.strip('" '):
                return value.strip('" ')
    return None


def find_browser(winreg=None, exists=os.path.isfile, environ=None):
    """(name, path) of Microsoft Edge, else Google Chrome; None if neither is found."""
    environ = os.environ if environ is None else environ
    if winreg is None:
        try:
            import winreg
        except ImportError:
            winreg = None
    pf = [environ.get(k) for k in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA")]
    pf = [p for p in pf if p]
    spots = {
        "Microsoft Edge": ("msedge.exe", [os.path.join(p, "Microsoft", "Edge", "Application", "msedge.exe") for p in pf[:2]]),
        "Google Chrome": ("chrome.exe", [os.path.join(p, "Google", "Chrome", "Application", "chrome.exe") for p in pf]),
    }
    for name, (exe, fallbacks) in spots.items():
        candidates = []
        if winreg is not None:
            reg = registry_path(winreg, exe)
            if reg:
                candidates.append(reg)
        candidates += fallbacks
        for c in candidates:
            if exists(c):
                return name, c
    return None


def browser_command(exe, url, profile):
    # --disable-sync/--disable-extensions/msImplicitSignin: without them a fresh Edge profile signs in
    # with the Windows account by itself and pulls that account's synced extensions into the app window.
    return [exe, "--app=" + url, "--user-data-dir=" + str(profile), "--no-first-run",
            "--no-default-browser-check", "--disable-sync", "--disable-extensions",
            "--disable-features=msImplicitSignin",
            "--window-size=" + WINDOW_SIZE]


def wait_for_window(proc, beat, now=time.monotonic, sleep=time.sleep):
    """Block until the app window is gone; returns why. beat() -> monotonic time of the last page
    request (/draft) or None. Rules, all of them always active:
      'exit'         the browser process ended, and not at once (an early end means it handed the
                     window to another browser process, so it says nothing about our window);
      'idle'         at least one page request was seen and none arrived for IDLE_LIMIT;
      'no-heartbeat' the process ended at once and the page never made a request."""
    start = last = now()
    resumed = ended_at = None
    while True:
        t = now()
        if t - last > RESUME_GAP:            # the machine slept: forget the old silence
            resumed = t
        last = t
        exited = proc.poll() is not None
        if exited and ended_at is None:
            ended_at = t
            if ended_at - start >= EARLY_EXIT:
                return "exit"
        b = beat()
        if b is not None:
            if t - max(b, resumed or b) > IDLE_LIMIT:
                return "idle"
        elif exited and t - start > FIRST_BEAT:
            return "no-heartbeat"
        sleep(1.0)


# ---------- helper access ----------

def fetch_draft(port, urlopen=urllib.request.urlopen):
    """The /draft JSON of whatever answers on 127.0.0.1:<port> as a helper would, else None."""
    try:
        with urlopen("http://127.0.0.1:%d/draft" % port, timeout=2) as r:
            if r.status != 200:
                return None
            data = json.loads(r.read(65536).decode("utf-8"))
    except Exception:
        return None
    return data if isinstance(data, dict) and data.get("v") == 1 and "phase" in data else None


def probe_helper(port, urlopen=urllib.request.urlopen):
    """'demo' or 'live' if this tool is running on the port in that mode, else None. Needs /draft to
    say so itself: app == "lol-matchup" and mode in ("demo", "live"). Anything else, including a
    helper that does not report these fields yet, counts as some other program."""
    data = fetch_draft(port, urlopen)
    if data and data.get("app") == "lol-matchup" and data.get("mode") in ("demo", "live"):
        return data["mode"]
    return None


def profile_dir(base, port):
    """One browser profile per port, so one browser process belongs to exactly one helper. The default
    port keeps the plain name (and so its stored window settings)."""
    return Path(base) / ("app-profile" if port == DEFAULT_PORT else "app-profile-%d" % port)


def resolve_site_dir(frozen, meipass, here):
    if frozen and meipass:
        return Path(meipass) / "site"
    return Path(here).parent / "site"


# ---------- user-facing messages ----------

def message_box(text, title="Laneview", error=True, smoke=False):
    """Native message box (blocks until closed). Never in a smoke run, which must not wait."""
    if smoke:
        return
    try:
        import ctypes
        flags = (0x10 if error else 0x40) | 0x40000          # icon, topmost
        ctypes.windll.user32.MessageBoxW(None, text, title, flags)
    except Exception:
        try:
            sys.stderr.write(text + "\n")
        except Exception:
            pass


# ---------- main ----------

def parse_args(argv):
    ap = argparse.ArgumentParser(prog="app", add_help=False)
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    ap.add_argument("--demo", action="store_true")
    ap.add_argument("--local-data", action="store_true")
    ap.add_argument("--page", default="index.html")
    ap.add_argument("--lockfile")
    a = ap.parse_args(argv)
    if not 0 <= a.port <= 65535:
        ap.error("port out of range")
    helper = ["--port", str(a.port)]
    if a.demo:
        helper.append("--demo")
    if a.local_data:
        helper.append("--local-data")
    if a.page != "index.html":
        helper += ["--page", a.page]
    if a.lockfile:
        helper += ["--lockfile", a.lockfile]
    return a, helper


def launch_window(browser, url, profile, applog):
    profile.mkdir(parents=True, exist_ok=True)
    cmd = browser_command(browser[1], url, profile)
    applog("opening %s window" % browser[0])
    return subprocess.Popen(cmd, close_fds=True)


def smoke_enabled(environ=None):
    return (os.environ if environ is None else environ).get("LOLMATCHUP_SMOKE") == "1"


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    smoke = smoke_enabled()
    base = data_dir()
    try:
        applog = AppLog(base / "app.log")
    except OSError:
        applog = None
    if applog is None:
        message_box("Laneview cannot write its log file in:\n%s" % base, smoke=smoke)
        return 1
    redirect_output(applog)
    applog("app start" + (" (smoke)" if smoke else ""))
    try:
        return _run(argv, smoke, base, applog)
    except SystemExit as e:
        applog("exit %r" % (e.code,))
        message_box("Laneview could not start. Details are in:\n%s" % applog.path, smoke=smoke)
        return 1
    except Exception:
        applog("crash:\n" + traceback.format_exc())
        message_box("Laneview stopped unexpectedly. Details are in:\n%s" % applog.path, smoke=smoke)
        return 1
    finally:
        applog("app stop")


def _run(argv, smoke, base, applog):
    try:
        args, helper_argv = parse_args(argv)
    except SystemExit:
        message_box("Unknown or invalid option. Allowed: --port --demo --local-data --page --lockfile", smoke=smoke)
        applog("bad arguments")
        return 2
    frozen = bool(getattr(sys, "frozen", False))
    site_dir = resolve_site_dir(frozen, getattr(sys, "_MEIPASS", None), HERE)
    if not (site_dir / args.page).is_file():
        applog("page file missing: %s" % (site_dir / args.page))
        message_box("The page file %s was not found. The download may be incomplete." % args.page, smoke=smoke)
        return 1

    browser = find_browser()
    wanted = "demo" if args.demo else "live"
    running = None if smoke or not args.port else probe_helper(args.port)
    if running and running != wanted:
        applog("port %d: Laneview already runs in %s mode" % (args.port, running))
        message_box("Laneview is already running on port %d in %s mode, and you asked for %s mode.\n\n"
                    "Close that window first, or start this one with --port <other number>." % (args.port, running, wanted),
                    smoke=smoke)
        return 1
    if running:
        applog("already running on port %d (%s); opening another window" % (args.port, running))
        url = "http://127.0.0.1:%d/" % args.port
        profile = profile_dir(base, args.port)
        if browser:
            try:
                launch_window(browser, url, profile, applog)
            except OSError as e:
                applog("could not open window: %s" % type(e).__name__)
                message_box("The browser window could not be opened.", smoke=smoke)
                return 1
        else:
            webbrowser.open(url)
        return 0

    if str(HERE) not in sys.path:
        sys.path.insert(0, str(HERE))
    import live                      # after the output redirect: it may print
    live.log = lambda msg: applog(msg)

    class _Exclusive(live.ThreadingHTTPServer):
        allow_reuse_address = False      # on Windows SO_REUSEADDR lets a second server bind a port that is in use
    live.ThreadingHTTPServer = _Exclusive
    live.SITE_DIR = site_dir

    beat_at = _BEAT
    beat_at[0] = None
    if not getattr(live.Draft.json, "stamped", False):
        real_json = live.Draft.json

        def stamped_json(self):
            _BEAT[0] = time.monotonic()        # the page polls /draft: proof that a window is open
            return real_json(self)
        stamped_json.stamped = True
        live.Draft.json = stamped_json

    result = {"code": 0}

    def supervise(url, server):
        try:
            if smoke:
                result["code"] = 0 if smoke_check(url, applog) else 1
            else:
                result["code"] = watch_window(url, browser, profile_dir(base, int(url.rsplit(":", 1)[1].strip("/"))), beat_at, applog)
        except Exception:
            applog("supervisor crash:\n" + traceback.format_exc())
            result["code"] = 1
        server.shutdown()

    def on_ready(url, server):
        threading.Thread(target=supervise, args=(url, server), daemon=True).start()

    try:
        live.main(helper_argv, on_ready=on_ready)
    except live.PortBusy:
        applog("port %d is busy" % args.port)
        message_box("Port %d is already used by another program, so Laneview cannot start.\n\n"
                    "Close that program, or start Laneview with --port <other number>." % args.port, smoke=smoke)
        return 1
    return result["code"]


def watch_window(url, browser, profile, beat_at, applog):
    if browser is None:
        applog("no Edge or Chrome found; using the default browser")
        try:
            webbrowser.open(url)
        except Exception:
            pass
        message_box("Laneview is running in your web browser at\n%s\n\n"
                    "Leave this message open while you use it. Click OK to stop." % url, error=False)
        return 0
    try:
        proc = launch_window(browser, url, profile, applog)
    except OSError as e:
        applog("could not open window: %s" % type(e).__name__)
        message_box("The browser window could not be opened.")
        return 1
    why = wait_for_window(proc, lambda: beat_at[0])
    applog("window closed (%s)" % why)
    return 0


def smoke_check(url, applog):
    """Build check: the helper answers /draft and serves the page. Nothing else."""
    port = int(url.rsplit(":", 1)[1].strip("/"))
    deadline = time.monotonic() + SMOKE_TIMEOUT
    while time.monotonic() < deadline:
        if fetch_draft(port):
            break
        time.sleep(0.3)
    else:
        applog("smoke failed: /draft did not answer")
        return False
    try:
        with urllib.request.urlopen(url, timeout=5) as r:
            body = r.read(4096).lower()
            ok = r.status == 200 and b"<html" in body
    except Exception:
        ok = False
    applog("smoke ok" if ok else "smoke failed: page did not load")
    return ok


if __name__ == "__main__":
    sys.exit(main())
