use crate::install::{Paths, Settings};
use serde::Deserialize;
use std::{
    env, fs,
    io::{self, ErrorKind, Write},
    path::{Path, PathBuf},
};
use tauri::Manager;

type Result<T> = std::result::Result<T, Box<dyn std::error::Error>>;
const RECEIPT: &str = ".electron-handoff";
/// Written by windows/hooks.nsh after it moves the Electron data in place.
const INSTALLER_MOVE: &str = ".electron-installer-move";

#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
struct Manifest {
    schema: u32,
    source: String,
    id: String,
    harness_home: PathBuf,
    ga_root: PathBuf,
    ga_root_mode: RootMode,
}

#[derive(Deserialize)]
#[serde(rename_all = "lowercase")]
enum RootMode {
    Copy,
    Reuse,
}

fn source_dir(path: &Path) -> Result<PathBuf> {
    if !path.is_absolute() {
        return Err("Migration source must be an absolute path".into());
    }
    let resolved = path.canonicalize()?;
    if !resolved.is_dir() {
        return Err(format!("Migration source is not a directory: {}", path.display()).into());
    }
    Ok(resolved)
}

fn copy_tree(source: &Path, target: &Path, checkout: bool) -> Result<()> {
    fs::create_dir(target)?;
    for entry in fs::read_dir(source)? {
        let entry = entry?;
        let name = entry.file_name();
        if checkout
            && [".git", "__pycache__", "mykey.py", "temp"]
                .iter()
                .any(|skip| name == *skip)
        {
            continue;
        }
        let kind = entry.file_type()?;
        let source = entry.path();
        let target = target.join(name);
        if kind.is_dir() {
            copy_tree(&source, &target, checkout)?;
        } else if kind.is_file() {
            fs::copy(&source, &target)?;
        } else {
            return Err(format!("Unsupported migration entry: {}", source.display()).into());
        }
    }
    Ok(())
}

#[cfg(windows)]
fn publish(source: &Path, target: &Path) -> io::Result<()> {
    use std::os::windows::ffi::OsStrExt;
    #[link(name = "kernel32")]
    extern "system" {
        fn MoveFileW(source: *const u16, target: *const u16) -> i32;
    }
    let wide = |path: &Path| {
        path.as_os_str()
            .encode_wide()
            .chain(Some(0))
            .collect::<Vec<_>>()
    };
    let (source, target) = (wide(source), wide(target));
    // Both buffers are NUL-terminated and live for the duration of the call.
    if unsafe { MoveFileW(source.as_ptr(), target.as_ptr()) } == 0 {
        return Err(io::Error::last_os_error());
    }
    Ok(())
}

#[cfg(any(target_os = "linux", target_os = "macos"))]
fn publish(source: &Path, target: &Path) -> io::Result<()> {
    use std::{ffi::CString, os::unix::ffi::OsStrExt};
    let source = CString::new(source.as_os_str().as_bytes())?;
    let target = CString::new(target.as_os_str().as_bytes())?;
    // CString keeps both paths NUL-terminated and valid through the call.
    #[cfg(target_os = "linux")]
    let result = unsafe {
        libc::syscall(
            libc::SYS_renameat2,
            libc::AT_FDCWD,
            source.as_ptr(),
            libc::AT_FDCWD,
            target.as_ptr(),
            libc::RENAME_NOREPLACE,
        )
    };
    #[cfg(target_os = "macos")]
    let result = unsafe { libc::renamex_np(source.as_ptr(), target.as_ptr(), libc::RENAME_EXCL) };
    if result != 0 {
        return Err(io::Error::last_os_error());
    }
    Ok(())
}

#[cfg(not(any(windows, target_os = "linux", target_os = "macos")))]
fn publish(_source: &Path, _target: &Path) -> io::Result<()> {
    Err(io::Error::new(
        ErrorKind::Unsupported,
        "Migration is unavailable on this platform",
    ))
}

pub fn import_on_first_launch(app: &tauri::AppHandle) -> Result<()> {
    let handoff = app
        .path()
        .home_dir()?
        .join(".ga-harness-migration/electron-to-tauri.json");
    let raw = match fs::read(&handoff) {
        Ok(raw) => raw,
        Err(err) if err.kind() == ErrorKind::NotFound => return Ok(()),
        Err(err) => return Err(err.into()),
    };
    let manifest: Manifest = serde_json::from_slice(&raw)?;
    if manifest.schema != 1 || manifest.source != "gah-electron" || manifest.id.is_empty() {
        return Err("Unsupported Electron migration manifest".into());
    }
    let data = app.path().app_local_data_dir()?;
    match fs::symlink_metadata(&data) {
        Ok(meta)
            if meta.file_type().is_dir()
                && fs::read(data.join(RECEIPT)).ok().as_deref() == Some(raw.as_slice()) =>
        {
            // A previous launch committed this handoff and stopped before consuming it.
            return consume(&handoff, &raw);
        }
        Ok(meta) if meta.file_type().is_dir() && data.join(INSTALLER_MOVE).is_file() => {
            // The Tauri installer already moved the Electron data here and removed Electron.
            fs::remove_file(&handoff)?;
            return Ok(());
        }
        Ok(_) => return Err(format!("Tauri data already exists at {}", data.display()).into()),
        Err(err) if err.kind() == ErrorKind::NotFound => (),
        Err(err) => return Err(err.into()),
    }
    if Paths::locked() || env::var_os("GAH_TAURI_HOME").is_some() {
        return Err("Clear Tauri directory overrides before importing".into());
    }
    let harness = source_dir(&manifest.harness_home)?;
    let root = source_dir(&manifest.ga_root)?;
    if !root.join("agentmain.py").is_file() {
        return Err("GenericAgent entry point is missing".into());
    }
    let parent = data.parent().ok_or("Tauri data has no parent directory")?;
    fs::create_dir_all(parent)?;
    let parent = parent.canonicalize()?;
    if parent.starts_with(&harness) || parent.starts_with(&root) {
        return Err("Migration source overlaps the Tauri destination".into());
    }
    let destination = parent.join(data.file_name().ok_or("Invalid Tauri data path")?);
    let stage = tempfile::Builder::new()
        .prefix(".gah-import-")
        .tempdir_in(&parent)?;
    let staged_data = stage.path().join("app-data");
    fs::create_dir(&staged_data)?;
    copy_tree(&harness, &staged_data.join("data"), false)?;
    let selected = match manifest.ga_root_mode {
        RootMode::Copy => {
            let copied = staged_data.join("GenericAgent");
            copy_tree(&root, &copied, true)?;
            if !copied.join("agentmain.py").is_file() {
                return Err("Copied GenericAgent entry point is missing".into());
            }
            data.join("GenericAgent")
        }
        RootMode::Reuse => root,
    };
    let settings = Settings {
        custom: Some(selected),
        ..Settings::default()
    };
    let mut config = fs::File::create(staged_data.join("desktop.json"))?;
    serde_json::to_writer_pretty(&mut config, &settings)?;
    config.flush()?;
    config.sync_all()?;
    drop(config);
    fs::write(staged_data.join(RECEIPT), &raw)?;
    publish(&staged_data, &destination)?;
    consume(&handoff, &raw)
}

/// Only the committed import can acknowledge this attempt. Call after the main WebView
/// finishes loading the authenticated backend (never on the startup or error page).
/// The import receipt survives a crash between committing the copied data and first load.
pub fn confirm_ready(app: &tauri::AppHandle) -> Result<()> {
    let imported = app.path().app_local_data_dir()?.join(RECEIPT);
    let raw = match fs::read(imported) {
        Ok(raw) => raw,
        Err(e) if e.kind() == ErrorKind::NotFound => return Ok(()),
        Err(e) => return Err(e.into()),
    };
    let manifest: Manifest = serde_json::from_slice(&raw)?;
    if manifest.schema != 1 || manifest.source != "gah-electron" || manifest.id.is_empty() {
        return Err("Invalid committed Electron receipt".into());
    }
    #[cfg(target_os = "linux")]
    let target = PathBuf::from(env::var_os("APPIMAGE").ok_or("Not running from an AppImage")?);
    #[cfg(target_os = "macos")]
    let target = env::current_exe()?
        .ancestors()
        .find(|p| p.extension().is_some_and(|s| s == "app"))
        .ok_or("Not running from an app bundle")?
        .to_path_buf();
    #[cfg(not(any(target_os = "linux", target_os = "macos")))]
    let target = env::current_exe()?;
    if !target.is_absolute() || !target.exists() {
        return Err("Missing installed Tauri app".into());
    }
    let receipt = app
        .path()
        .home_dir()?
        .join(".ga-harness-migration/tauri-ready.json");
    let bytes = serde_json::to_vec(&serde_json::json!({"id": manifest.id, "target": target}))?;
    if fs::read(&receipt).ok().as_deref() != Some(bytes.as_slice()) {
        let mut pending =
            tempfile::NamedTempFile::new_in(receipt.parent().ok_or("Invalid receipt directory")?)?;
        pending.write_all(&bytes)?;
        pending.as_file().sync_all()?;
        pending.persist(&receipt)?;
    }
    Ok(())
}

fn consume(handoff: &Path, imported: &[u8]) -> Result<()> {
    if fs::read(handoff)? == imported {
        fs::remove_file(handoff)?;
    }
    Ok(())
}
