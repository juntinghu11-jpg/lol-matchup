"""Checks for helper_main.py (the shell's helper entry). Run: python live/test_helper_main.py"""
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import helper_main

PY = sys.executable
tmp = tempfile.mkdtemp(prefix="lolhelper-test-")
ENV = dict(os.environ, LOCALAPPDATA=tmp, XDG_DATA_HOME=tmp)
procs = []


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def start(*args, stdin=subprocess.DEVNULL):
    p = subprocess.Popen([PY, "-I", os.path.join(HERE, "helper_main.py"), *args], stdin=stdin,
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=ENV, text=True)
    procs.append(p)
    return p


def ready_line(p, timeout=20):
    box = []
    t = threading.Thread(target=lambda: box.append(p.stdout.readline()), daemon=True)
    t.start()
    t.join(timeout)
    return box[0].strip() if box else None


def wait_exit(p, limit):
    t0 = time.time()
    try:
        p.wait(limit)
    except subprocess.TimeoutExpired:
        return None
    return time.time() - t0


def sleeper(seconds):
    p = subprocess.Popen([PY, "-I", "-c", "import time; time.sleep(%s)" % seconds])
    procs.append(p)
    return p


try:
    # option parsing: own options are removed, everything else is left for live.main
    own, rest = helper_main.parse_args(["--demo", "--port", "9000", "--parent-pid", "42", "--page", "x.html",
                                        "--exit-on-stdin-eof", "--access-log", "a.log"])
    assert (own.port, own.parent_pid, own.exit_on_stdin_eof, own.access_log) == (9000, 42, True, "a.log")
    assert rest == ["--demo", "--page", "x.html"]
    own, rest = helper_main.parse_args([])
    assert own.port == 8766 and own.parent_pid is None and rest == []

    # page stamp: file, short hash, size; build stamp from the bundled file
    import hashlib
    sd = os.path.join(tmp, "site")
    os.makedirs(sd)
    open(os.path.join(sd, "index.html"), "wb").write(b"<html>x</html>")
    want = hashlib.sha256(b"<html>x</html>").hexdigest()[:12]
    assert helper_main.page_stamp(sd, ["--demo"]) == "index.html sha256=%s 14 bytes" % want
    assert helper_main.page_stamp(sd, ["--page", "gone.html"]) == "gone.html missing"
    assert helper_main.build_stamp(False, None) == "source"
    open(os.path.join(sd, "build-info.txt"), "w").write("2026-01-01 00:00:00 UTC\n")
    assert helper_main.build_stamp(True, sd) == "2026-01-01 00:00:00 UTC"
    assert helper_main.build_stamp(True, tmp) == "unknown"

    # parent checker: own pid alive; a pid that does not exist is gone; a process that ends is noticed
    alive, close = helper_main.parent_checker(os.getpid())
    assert alive()
    close()
    child = sleeper(1.5)
    alive, close = helper_main.parent_checker(child.pid)
    assert alive()
    child.wait()
    time.sleep(0.2)
    assert not alive()
    close()
    dead_pid = child.pid
    alive, close = helper_main.parent_checker(dead_pid)
    assert not alive()
    close()

    # a parent that does not exist: exit at once, no READY, nothing on stdout
    p = start("--demo", "--parent-pid", str(dead_pid), "--port", str(free_port()))
    took = wait_exit(p, 5)
    assert took is not None and p.returncode == 0, "did not exit"
    assert p.stdout.read() == ""

    # live parent: exactly one READY line, /draft answers with the helper fields, then silence on stdout
    port = free_port()
    parent = sleeper(6)
    p = start("--demo", "--local-data", "--parent-pid", str(parent.pid), "--port", str(port))
    assert ready_line(p) == "READY %d" % port
    with urllib.request.urlopen("http://127.0.0.1:%d/draft" % port, timeout=5) as r:
        d = json.loads(r.read())
    assert d["v"] == 1 and d.get("mode") in ("demo", None)
    # the parent ends: the helper follows within 5 s (poll is 2 s)
    parent.kill()
    parent.wait()
    took = wait_exit(p, 6)
    assert took is not None and took <= 5, took
    assert p.stdout.read() == "", "stdout must carry only the READY line"
    log = open(os.path.join(tmp, "lol-matchup", "helper.log"), encoding="utf-8").read()
    assert "ready on port %d" % port in log and "helper stop" in log
    for word in ("password", "authorization"):
        assert word not in log.lower()

    # the first port is busy: the next one is used
    blocker = socket.socket()
    blocker.bind(("127.0.0.1", 0))
    blocker.listen(1)
    busy = blocker.getsockname()[1]
    parent = sleeper(30)
    p = start("--demo", "--parent-pid", str(parent.pid), "--port", str(busy))
    line = ready_line(p)
    assert line == "READY %d" % (busy + 1) or line.startswith("READY "), line
    assert line != "READY %d" % busy
    parent.kill()
    parent.wait()
    assert wait_exit(p, 6) is not None
    blocker.close()

    # stdin closed (the shell's normal exit): clean stop without a parent pid
    p = start("--demo", "--exit-on-stdin-eof", "--port", str(free_port()), stdin=subprocess.PIPE)
    assert ready_line(p).startswith("READY ")
    p.stdin.close()
    assert wait_exit(p, 5) is not None and p.returncode == 0

    # access log is opt-in and records method + path only
    alog = os.path.join(tmp, "access.log")
    port = free_port()
    p = start("--demo", "--access-log", alog, "--exit-on-stdin-eof", "--port", str(port), stdin=subprocess.PIPE)
    assert ready_line(p) == "READY %d" % port
    urllib.request.urlopen("http://127.0.0.1:%d/draft?secret=1" % port, timeout=5).read()
    urllib.request.urlopen("http://127.0.0.1:%d/" % port, timeout=5).read()
    p.stdin.close()
    assert wait_exit(p, 5) is not None
    lines = open(alog, encoding="utf-8").read().splitlines()
    assert lines == ["GET /draft", "GET /"], lines

    # bad page option: clean failure, no READY
    p = start("--demo", "--page", "nope.html", "--port", str(free_port()))
    assert wait_exit(p, 10) is not None and p.returncode != 0 and p.stdout.read() == ""
finally:
    for q in procs:
        if q.poll() is None:
            q.kill()
    import shutil
    shutil.rmtree(tmp, ignore_errors=True)
print("all tests passed")
