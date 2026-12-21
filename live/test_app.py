"""Plain-assert checks for app.py (launcher logic with fakes). Run: python live/test_app.py"""
import http.server
import json
import os
import shutil
import socket
import sys
import tempfile
import threading
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import app

tmp = tempfile.mkdtemp(prefix="lolapp-test-")
saved_env = {k: os.environ.get(k) for k in ("LOCALAPPDATA", "XDG_DATA_HOME", "LOLMATCHUP_SMOKE")}
saved_io = (sys.stdout, sys.stderr)


def restore():
    sys.stdout, sys.stderr = saved_io
    for k, v in saved_env.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


try:
    # 1. data folder
    assert app.data_dir({"LOCALAPPDATA": r"C:\x\Local"}, "win32") == Path(r"C:\x\Local") / "lol-matchup"
    assert app.data_dir({"XDG_DATA_HOME": "/x/share"}, "linux") == Path("/x/share") / "lol-matchup"

    # 2. log: truncation, line format, redirect when stdout/stderr are None (windowed build)
    big = os.path.join(tmp, "big.log")
    with open(big, "w") as f:
        f.write("x" * 2000)
    assert app.truncate_log(big, limit=1000) and os.path.getsize(big) == 0
    assert not app.truncate_log(big, limit=1000)
    assert not app.truncate_log(os.path.join(tmp, "missing.log"))
    lg = app.AppLog(os.path.join(tmp, "sub", "app.log"))
    sys.stdout = sys.stderr = None
    app.redirect_output(lg)
    print("printed with no console")
    sys.stderr.write("error text\n")
    lg("hello")
    sys.stdout, sys.stderr = saved_io
    text = open(lg.path, encoding="utf-8").read()
    assert "printed with no console" in text and "error text" in text
    assert text.rstrip().endswith(" hello") and text.splitlines()[-1][4] == "-"

    # 3. browser discovery with a fake registry and fake file system
    class FakeKey:
        def __init__(self, v): self.v = v
        def __enter__(self): return self
        def __exit__(self, *a): return False

    class FakeReg:
        HKEY_LOCAL_MACHINE, HKEY_CURRENT_USER = "HKLM", "HKCU"
        KEY_READ, KEY_WOW64_64KEY, KEY_WOW64_32KEY = 1, 0x100, 0x200

        def __init__(self, values): self.values = values
        def OpenKey(self, hive, sub, res, access):
            exe = sub.rsplit("\\", 1)[1]
            if (hive, exe) not in self.values:
                raise FileNotFoundError(sub)
            return FakeKey(self.values[(hive, exe)])
        def QueryValueEx(self, key, name):
            assert name == ""
            return key.v, 1

    edge_reg = r"C:\Edge\msedge.exe"
    chrome_reg = r"C:\Chrome\chrome.exe"
    env = {"ProgramFiles(x86)": r"C:\PF86", "ProgramFiles": r"C:\PF", "LOCALAPPDATA": r"C:\Local"}
    everything = lambda p: True
    nothing = lambda p: False
    assert app.find_browser(FakeReg({("HKLM", "msedge.exe"): '"%s"' % edge_reg}), everything, env) == ("Microsoft Edge", edge_reg)
    assert app.find_browser(FakeReg({("HKCU", "chrome.exe"): chrome_reg}), lambda p: p == chrome_reg, env) == ("Google Chrome", chrome_reg)
    # registry points at a file that is gone: fall back to the usual folders
    got = app.find_browser(FakeReg({("HKLM", "msedge.exe"): edge_reg}), lambda p: p == os.path.join(r"C:\PF", "Microsoft", "Edge", "Application", "msedge.exe"), env)
    assert got and got[0] == "Microsoft Edge" and got[1].startswith(r"C:\PF")
    # Edge wins over Chrome when both exist
    both = app.find_browser(FakeReg({("HKLM", "msedge.exe"): edge_reg, ("HKLM", "chrome.exe"): chrome_reg}), everything, env)
    assert both[0] == "Microsoft Edge"
    # Chrome in the per-user folder
    got = app.find_browser(FakeReg({}), lambda p: p == os.path.join(r"C:\Local", "Google", "Chrome", "Application", "chrome.exe"), env)
    assert got and got[0] == "Google Chrome"
    assert app.find_browser(FakeReg({}), nothing, env) is None

    cmd = app.browser_command("E.exe", "http://127.0.0.1:1/", Path("P"))
    assert cmd[0] == "E.exe" and "--app=http://127.0.0.1:1/" in cmd and "--user-data-dir=P" in cmd
    assert "--no-first-run" in cmd and "--no-default-browser-check" in cmd and "--window-size=1600,1000" in cmd
    assert "--disable-sync" in cmd and "--disable-extensions" in cmd

    # 4. arguments passed to the helper
    a, h = app.parse_args([])
    assert h == ["--port", "8766"] and a.page == "index.html"
    a, h = app.parse_args(["--demo", "--local-data", "--page", "other.html", "--port", "8791", "--lockfile", r"C:\x\lockfile"])
    assert h == ["--port", "8791", "--demo", "--local-data", "--page", "other.html", "--lockfile", r"C:\x\lockfile"]
    for bad in (["--port", "99999"], ["--port", "x"], ["--nope"]):
        try:
            app.parse_args(bad)
            raise AssertionError("accepted %r" % bad)
        except SystemExit:
            pass

    # 5. single-instance detection with a fake urlopen
    class Resp:
        def __init__(self, status, body): self.status, self.body = status, body
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self, n=-1): return self.body

    def body(**kw):
        return json.dumps(dict({"v": 1, "phase": "None", "client": False}, **kw)).encode()
    ours_demo = body(app="lol-matchup", mode="demo")
    ours_live = body(app="lol-matchup", mode="live")
    assert app.fetch_draft(5, lambda u, timeout: Resp(200, body())) is not None
    assert app.probe_helper(5, lambda u, timeout: Resp(200, ours_demo)) == "demo"
    assert app.probe_helper(5, lambda u, timeout: Resp(200, ours_live)) == "live"
    # anything that does not say it is this tool, or says an unknown mode, is "some other program"
    for resp in (Resp(200, body()), Resp(200, body(app="other", mode="demo")), Resp(200, body(app="lol-matchup")),
                 Resp(200, body(app="lol-matchup", mode="test")), Resp(200, body(app="lol-matchup", mode=None)),
                 Resp(200, json.dumps({"v": 2, "phase": "x", "app": "lol-matchup", "mode": "live"}).encode()),
                 Resp(200, b"<html>"), Resp(500, ours_live)):
        assert app.probe_helper(5, lambda u, timeout, r=resp: r) is None
    assert app.probe_helper(5, lambda u, timeout: (_ for _ in ()).throw(OSError())) is None
    seen = []
    app.probe_helper(1234, lambda u, timeout: seen.append(u) or Resp(200, ours_live))
    assert seen == ["http://127.0.0.1:1234/draft"]
    # profile per port; the default port keeps the plain name
    assert app.profile_dir("B", 8766) == Path("B") / "app-profile"
    assert app.profile_dir("B", 8791) == Path("B") / "app-profile-8791"
    assert app.profile_dir("B", 8792) != app.profile_dir("B", 8791)

    # 6. frozen / source path resolution
    assert app.resolve_site_dir(True, r"C:\Temp\_MEI1", Path(r"C:\r\live")) == Path(r"C:\Temp\_MEI1") / "site"
    assert app.resolve_site_dir(False, None, Path("/r/live")) == Path("/r") / "site"
    assert app.resolve_site_dir(True, None, Path("/r/live")) == Path("/r") / "site"

    # 7. waiting for the window: normal exit, hand-off fallback, no heartbeat
    class Clock:
        def __init__(self): self.t = 0.0
        def now(self): return self.t
        def sleep(self, d): self.t += d

    class Proc:
        def __init__(self, clk, ends_at=None): self.clk, self.ends_at = clk, ends_at
        def poll(self): return None if self.ends_at is None or self.clk.t < self.ends_at else 0

    def run(ends_at, beats, limit=5000, jump=None):
        """beats(t) -> last page request time or None. Returns (why, time)."""
        c = Clock()
        sleeps = [0]

        def sleep(d):
            sleeps[0] += 1
            if jump and sleeps[0] == jump[0]:
                c.t += jump[1]
            c.t += d
            if c.t > limit:
                raise TimeoutError("still waiting")
        why = app.wait_for_window(Proc(c, ends_at), lambda: beats(c.t), c.now, sleep)
        return why, c.t

    steady = lambda stop: (lambda t: None if t < 3 else min(t - t % 2, stop))
    # browser process ends after a minute: window is gone
    assert run(60, steady(1e9))[0] == "exit"
    # process ends at once (hand-off) and the page never asks: give up
    assert run(0.5, lambda t: None)[0] == "no-heartbeat"
    # hand-off, page polls until t=100, then silence: idle after the limit
    why, t = run(0.5, steady(100))
    assert why == "idle" and 100 + app.IDLE_LIMIT <= t <= 100 + app.IDLE_LIMIT + 3
    # the browser process NEVER exits (shared profile) but page requests stop: still ends
    why, t = run(None, steady(100))
    assert why == "idle" and 100 + app.IDLE_LIMIT <= t <= 100 + app.IDLE_LIMIT + 3
    # never exits and the page never asked: keeps waiting (no early exit on silence alone)
    try:
        run(None, lambda t: None, limit=2000)
        raise AssertionError("gave up without ever seeing a page request")
    except TimeoutError:
        pass
    # minimised window: one request a minute for ten minutes is not idle
    why, t = run(None, lambda t: None if t < 3 else min(t - t % 60, 600))
    assert why == "idle" and t >= 600 + app.IDLE_LIMIT
    # the PC sleeps for an hour while the page was polling: not idle right after waking
    why, t = run(None, lambda t: None if t < 3 else (min(t, 50) if t < 3000 else min(t - t % 2, 3700)), jump=(50, 3000))
    assert why == "idle" and t >= 3700 + app.IDLE_LIMIT, (why, t)

    # 8. smoke flag only ever means "1"
    assert app.smoke_enabled({"LOLMATCHUP_SMOKE": "1"})
    for v in ("0", "", "true", "yes", "11"):
        assert not app.smoke_enabled({"LOLMATCHUP_SMOKE": v})
    assert not app.smoke_enabled({})

    # --- end-to-end through app.main, profile folder redirected into tmp ---
    home = os.path.join(tmp, "home")
    os.makedirs(home)
    os.environ["LOCALAPPDATA"] = home
    os.environ["XDG_DATA_HOME"] = home
    boxes, launches = [], []
    real_box, real_launch, real_find = app.message_box, app.launch_window, app.find_browser
    app.message_box = lambda text, *a, **k: boxes.append((text, k.get("smoke")))
    app.launch_window = lambda browser, url, profile, applog: launches.append((browser, url, profile))
    app.find_browser = lambda *a, **k: ("Fake", "fake.exe")
    logfile = Path(home) / "lol-matchup" / "app.log"
    try:
        # 9. smoke run: serves demo page + /draft, opens no window, exits 0, nothing else
        os.environ["LOLMATCHUP_SMOKE"] = "1"
        port = free_port()
        code = app.main(["--demo", "--local-data", "--port", str(port)])
        sys.stdout, sys.stderr = saved_io
        log = logfile.read_text(encoding="utf-8")
        assert code == 0 and not launches and not boxes, (code, launches, boxes, log)
        assert "app start (smoke)" in log and "serving http://127.0.0.1:%d/" % port in log
        assert "smoke ok" in log and log.rstrip().endswith("app stop")
        # the helper (and its store default) lives in the profile, not next to the program
        import live
        assert live.default_store_path().resolve().is_relative_to(Path(home).resolve())
        assert live.SITE_DIR == Path(app.HERE).parent / "site"

        # 10. smoke run on a busy port fails (never reports "another copy is fine"), no message box
        blocker = socket.socket()
        blocker.bind(("127.0.0.1", 0))
        blocker.listen(1)
        busy = blocker.getsockname()[1]
        code = app.main(["--demo", "--local-data", "--port", str(busy)])
        sys.stdout, sys.stderr = saved_io
        assert code == 1 and not launches
        blocker.close()

        # 11. page file missing: message, exit 1
        os.environ.pop("LOLMATCHUP_SMOKE")
        code = app.main(["--demo", "--page", "nope.html", "--port", str(free_port())])
        sys.stdout, sys.stderr = saved_io
        assert code == 1 and boxes and "nope.html" in boxes[-1][0]

        # 12. port taken by something that is not this helper: plain message, exit 1, no window
        boxes.clear()
        blocker = socket.socket()
        blocker.bind(("127.0.0.1", 0))
        blocker.listen(1)
        busy = blocker.getsockname()[1]
        code = app.main(["--demo", "--local-data", "--port", str(busy)])
        sys.stdout, sys.stderr = saved_io
        blocker.close()
        assert code == 1 and not launches and len(boxes) == 1 and str(busy) in boxes[0][0]
        assert "Traceback" not in boxes[0][0]

        # 13. already running in the same mode: another window on the same server, own port profile
        boxes.clear()
        mode_now = ["demo"]
        fields = [True]

        class Fake(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                d = {"v": 1, "phase": "None"}
                if fields[0]:
                    d.update(app="lol-matchup", mode=mode_now[0])
                body = json.dumps(d).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            def log_message(self, *a): pass
        fake = http.server.HTTPServer(("127.0.0.1", 0), Fake)
        threading.Thread(target=fake.serve_forever, daemon=True).start()
        fport = fake.server_address[1]
        code = app.main(["--demo", "--port", str(fport)])
        sys.stdout, sys.stderr = saved_io
        assert code == 0 and not boxes
        assert launches == [(("Fake", "fake.exe"), "http://127.0.0.1:%d/" % fport, Path(home) / "lol-matchup" / ("app-profile-%d" % fport))], launches
        assert "already running on port %d (demo)" % fport in logfile.read_text(encoding="utf-8")

        # 13b. the listener runs in the other mode: message names it, no window, no second server
        launches.clear()
        code = app.main(["--port", str(fport)])             # no --demo = live mode wanted
        sys.stdout, sys.stderr = saved_io
        assert code == 1 and not launches and len(boxes) == 1
        assert "demo mode" in boxes[0][0] and "live mode" in boxes[0][0] and str(fport) in boxes[0][0]
        boxes.clear()
        mode_now[0] = "live"
        code = app.main(["--demo", "--port", str(fport)])
        sys.stdout, sys.stderr = saved_io
        assert code == 1 and not launches and "running on port %d in live mode" % fport in boxes[0][0]

        # 13c. a listener that does not identify itself (any service, or an older helper) is "port in use"
        boxes.clear()
        fields[0] = False
        code = app.main(["--demo", "--port", str(fport)])
        sys.stdout, sys.stderr = saved_io
        fake.shutdown()
        fake.server_close()
        assert code == 1 and not launches and len(boxes) == 1 and "another program" in boxes[0][0], (code, launches, boxes)

        # 14. a bad option never starts anything
        launches.clear()
        assert app.main(["--bogus"]) == 2 and not launches
        sys.stdout, sys.stderr = saved_io
    finally:
        app.message_box, app.launch_window, app.find_browser = real_box, real_launch, real_find

    # 15. nothing sensitive: the log has no lockfile path contents, headers or request lines
    final = logfile.read_text(encoding="utf-8").lower()
    for word in ("password", "authorization", "riot:", "get /", "host:"):
        assert word not in final, word
finally:
    restore()
    shutil.rmtree(tmp, ignore_errors=True)
print("all tests passed")
