fn main() {
    // the target triple, to find the sidecar under its triple-suffixed name
    println!(
        "cargo:rustc-env=TARGET_TRIPLE={}",
        std::env::var("TARGET").unwrap_or_default()
    );
    tauri_build::build()
}
