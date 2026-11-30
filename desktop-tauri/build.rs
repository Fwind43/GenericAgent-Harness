fn main() {
    let manifest = tauri_build::AppManifest::new().commands(&["startup_status", "desktop_call"]);
    tauri_build::try_build(tauri_build::Attributes::new().app_manifest(manifest))
        .expect("failed to configure Tauri build");
}
