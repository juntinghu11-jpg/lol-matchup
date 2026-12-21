// Desktop shell: starts the Python helper (a sidecar exe), waits for its READY line, then shows the page
// the helper serves. The webview never leaves the helper's origin; every other link opens in the default
// browser. No Tauri commands, no capabilities: the page gets no access to this process.
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

use std::io::{BufRead, BufReader};
use std::path::PathBuf;
use std::process::{Child, ChildStdin, Command, Stdio};
use std::sync::atomic::{AtomicU16, Ordering};
use std::sync::{mpsc, Mutex};
use std::time::{Duration, Instant};

use tauri::webview::NewWindowResponse;
use tauri::{Manager, RunEvent, Url, WebviewUrl, WebviewWindowBuilder};

const HELPER_NAME: &str = "laneview-helper";
const READY_TIMEOUT: Duration = Duration::from_secs(15);
const STOP_GRACE: Duration = Duration::from_secs(3);
#[cfg(windows)]
const CREATE_NO_WINDOW: u32 = 0x0800_0000;

/// Port the helper reported; 0 until it is ready.
static PORT: AtomicU16 = AtomicU16::new(0);

struct Helper {
    child: Child,
    stdin: Option<ChildStdin>,
}

struct HelperState(Mutex<Option<Helper>>);

fn is_helper_origin(url: &Url, port: u16) -> bool {
    port != 0 && url.scheme() == "http" && url.host_str() == Some("127.0.0.1") && url.port() == Some(port)
}

fn is_helper_url(url: &Url) -> bool {
    is_helper_origin(url, PORT.load(Ordering::SeqCst))
}

/// The built-in "starting" page (tauri://localhost, or http(s)://tauri.localhost on Windows).
fn is_app_url(url: &Url) -> bool {
    match url.scheme() {
        "tauri" => true,
        "http" | "https" => url.host_str() == Some("tauri.localhost"),
        _ => false,
    }
}

fn open_in_browser(url: &Url) {
    if !matches!(url.scheme(), "http" | "https") {
        return;
    }
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        let _ = Command::new("rundll32")
            .args(["url.dll,FileProtocolHandler", url.as_str()])
            .creation_flags(CREATE_NO_WINDOW)
            .spawn();
    }
}

fn data_dir() -> PathBuf {
    std::env::var_os("LOCALAPPDATA")
        .map(PathBuf::from)
        .unwrap_or_else(std::env::temp_dir)
        .join("lol-matchup")
}

#[cfg(windows)]
fn message_box(text: &str, title: &str) {
    use std::os::windows::ffi::OsStrExt;
    #[link(name = "user32")]
    extern "system" {
        fn MessageBoxW(hwnd: *mut std::ffi::c_void, text: *const u16, caption: *const u16, kind: u32) -> i32;
    }
    let wide = |s: &str| -> Vec<u16> { std::ffi::OsStr::new(s).encode_wide().chain(Some(0)).collect() };
    let (t, c) = (wide(text), wide(title));
    // MB_OK | MB_ICONERROR | MB_TOPMOST
    unsafe { MessageBoxW(std::ptr::null_mut(), t.as_ptr(), c.as_ptr(), 0x10 | 0x40000) };
}

#[cfg(not(windows))]
fn message_box(text: &str, _title: &str) {
    eprintln!("{text}");
}

fn locate_helper() -> Option<PathBuf> {
    let exe = std::env::current_exe().ok()?;
    let dir = exe.parent()?;
    let ext = if cfg!(windows) { ".exe" } else { "" };
    let triple_name = format!("{HELPER_NAME}-{}{ext}", env!("TARGET_TRIPLE"));
    [
        dir.join(format!("{HELPER_NAME}{ext}")),
        dir.join("binaries").join(format!("{HELPER_NAME}{ext}")),
        dir.join(&triple_name),
        dir.join("binaries").join(&triple_name),
    ]
    .into_iter()
    .find(|p| p.is_file())
}

/// Spawns the helper and waits for "READY <port>". Everything after the program name on our own
/// command line is handed to the helper (for example --demo).
fn start_helper() -> Result<(Helper, u16), String> {
    let path = locate_helper().ok_or("The helper program was not found next to this app.")?;
    let mut cmd = Command::new(&path);
    cmd.arg("--parent-pid")
        .arg(std::process::id().to_string())
        .arg("--exit-on-stdin-eof")
        .args(std::env::args().skip(1))
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::null());
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        cmd.creation_flags(CREATE_NO_WINDOW);
    }
    let mut child = cmd.spawn().map_err(|e| format!("The helper could not be started ({}).", e.kind()))?;
    let stdin = child.stdin.take();
    let stdout = child.stdout.take().ok_or("The helper has no output pipe.")?;
    let (tx, rx) = mpsc::channel::<u16>();
    std::thread::spawn(move || {
        let mut sent = false;
        for line in BufReader::new(stdout).lines().map_while(Result::ok) {
            if !sent {
                if let Some(p) = line.strip_prefix("READY ").and_then(|p| p.trim().parse::<u16>().ok()) {
                    sent = true;
                    let _ = tx.send(p);
                }
            }
            // keep reading until the helper closes the pipe, so it can never block on a full pipe
        }
    });
    let mut helper = Helper { child, stdin };
    let started = Instant::now();
    loop {
        match rx.recv_timeout(Duration::from_millis(200)) {
            Ok(port) => return Ok((helper, port)),
            Err(mpsc::RecvTimeoutError::Disconnected) => {
                stop_helper(&mut helper);
                return Err("The helper stopped before it was ready.".into());
            }
            Err(mpsc::RecvTimeoutError::Timeout) => {
                if started.elapsed() > READY_TIMEOUT {
                    stop_helper(&mut helper);
                    return Err("The helper did not become ready within 15 seconds.".into());
                }
            }
        }
    }
}

/// Normal stop: close the helper's stdin (it shuts down and cleans up), give it a moment, then force.
fn stop_helper(h: &mut Helper) {
    drop(h.stdin.take());
    let deadline = Instant::now() + STOP_GRACE;
    while Instant::now() < deadline {
        if matches!(h.child.try_wait(), Ok(Some(_))) {
            return;
        }
        std::thread::sleep(Duration::from_millis(100));
    }
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        let _ = Command::new("taskkill")
            .args(["/T", "/F", "/PID", &h.child.id().to_string()])
            .creation_flags(CREATE_NO_WINDOW)
            .status();
    }
    let _ = h.child.kill();
    let _ = h.child.wait();
}

fn main() {
    std::panic::set_hook(Box::new(|info| {
        let _ = std::fs::create_dir_all(data_dir());
        let _ = std::fs::write(data_dir().join("shell-panic.log"), format!("{info}"));
    }));
    let app = tauri::Builder::default()
        .plugin(tauri_plugin_single_instance::init(|app, _args, _cwd| {
            if let Some(w) = app.get_webview_window("main") {
                let _ = w.unminimize();
                let _ = w.show();
                let _ = w.set_focus();
            }
        }))
        .manage(HelperState(Mutex::new(None)))
        .setup(|app| {
            let window = WebviewWindowBuilder::new(app, "main", WebviewUrl::App("index.html".into()))
                .title("Laneview")
                .inner_size(1600.0, 1000.0)
                .min_inner_size(1000.0, 700.0)
                .on_navigation(|url| {
                    if is_helper_url(url) || is_app_url(url) {
                        true
                    } else {
                        open_in_browser(url);
                        false
                    }
                })
                .on_new_window(|url, _features| {
                    if !is_helper_url(&url) {
                        open_in_browser(&url);
                    }
                    NewWindowResponse::Deny
                })
                .build()?;
            let handle = app.handle().clone();
            std::thread::spawn(move || match start_helper() {
                Ok((helper, port)) => {
                    PORT.store(port, Ordering::SeqCst);
                    *handle.state::<HelperState>().0.lock().unwrap() = Some(helper);
                    if let Ok(url) = Url::parse(&format!("http://127.0.0.1:{port}/")) {
                        let _ = window.navigate(url);
                    }
                }
                Err(msg) => {
                    let log = data_dir().join("helper.log");
                    message_box(&format!("{msg}\n\nDetails: {}", log.display()), "Laneview");
                    handle.exit(1);
                }
            });
            Ok(())
        })
        .build(tauri::generate_context!())
        .expect("error while building the app");
    app.run(|handle, event| {
        if let RunEvent::Exit = event {
            let taken = handle.state::<HelperState>().0.lock().unwrap().take();
            if let Some(mut h) = taken {
                stop_helper(&mut h);
            }
        }
    });
}

#[cfg(test)]
mod tests {
    use super::*;

    fn u(s: &str) -> Url {
        Url::parse(s).unwrap()
    }

    #[test]
    fn helper_origin_is_exact() {
        assert!(is_helper_origin(&u("http://127.0.0.1:8766/"), 8766));
        assert!(is_helper_origin(&u("http://127.0.0.1:8766/games?x=1#a"), 8766));
        assert!(!is_helper_origin(&u("http://127.0.0.1:8767/"), 8766));
        assert!(!is_helper_origin(&u("http://127.0.0.1/"), 8766));
        assert!(!is_helper_origin(&u("http://localhost:8766/"), 8766));
        assert!(!is_helper_origin(&u("https://127.0.0.1:8766/"), 8766));
        assert!(!is_helper_origin(&u("http://127.0.0.1.example.com:8766/"), 8766));
        assert!(!is_helper_origin(&u("http://127.0.0.1:8766@example.com/"), 8766));
        assert!(!is_helper_origin(&u("https://example.com/"), 8766));
        assert!(!is_helper_origin(&u("http://127.0.0.1:0/"), 0)); // no port known yet: nothing matches
    }

    #[test]
    fn app_page_is_only_the_builtin_host() {
        assert!(is_app_url(&u("tauri://localhost/index.html")));
        assert!(is_app_url(&u("http://tauri.localhost/")));
        assert!(is_app_url(&u("https://tauri.localhost/index.html")));
        assert!(!is_app_url(&u("http://tauri.localhost.example.com/")));
        assert!(!is_app_url(&u("http://127.0.0.1:8766/")));
        assert!(!is_app_url(&u("file:///C:/x.html")));
    }
}
