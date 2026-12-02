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
        // Migration must carry the user's state: mykey.py (API keys), temp/ (Agent workspaces,
        // projects) and any .git history. Only regenerable bytecode caches are left behind.
        if checkout && name == "__pycache__" {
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
        Err(err) if err.kind() == ErrorKind::NotFound => return import_discovered(app),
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
        Ok(_) => {
            // This includes profiles moved by an older installer. Only a matching receipt
            // above proves this particular handoff was imported.
            return Err(format!(
                "Tauri 数据目录已存在：{}\n要使用现有 Tauri 数据，请将交接清单 {} 改名备份。\n要导入 Electron 数据，请先退出 Tauri，将现有 Tauri 数据目录改名备份，再启动 Tauri。",
                data.display(), handoff.display()
            ).into());
        }
        Err(err) if err.kind() == ErrorKind::NotFound => (),
        Err(err) => return Err(err.into()),
    }
    if Paths::locked() || env::var_os("GAH_TAURI_HOME").is_some() {
        return Err("Clear Tauri directory overrides before importing".into());
    }
    stage_import(&data, &manifest, &raw)?;
    consume(&handoff, &raw)
}

/// Without a handoff (Electron shells too old to publish one, or a fresh Tauri install next to
/// an existing Electron install), look for the Electron profile ourselves. Only a first launch
/// imports: any existing Tauri data directory, override, or incomplete Electron profile skips.
fn import_discovered(app: &tauri::AppHandle) -> Result<()> {
    let data = app.path().app_local_data_dir()?;
    match fs::symlink_metadata(&data) {
        Ok(_) => return Ok(()),
        Err(err) if err.kind() == ErrorKind::NotFound => (),
        Err(err) => return Err(err.into()),
    }
    if Paths::locked() || env::var_os("GAH_TAURI_HOME").is_some() {
        return Ok(());
    }
    let home = app.path().home_dir()?;
    let config = app.path().config_dir()?;
    let Some((harness, ga_root, mode)) = discover::electron(&home, &config) else {
        return Ok(());
    };
    let raw = serde_json::to_vec_pretty(&serde_json::json!({
        "schema": 1,
        "source": "gah-electron",
        "id": "auto-discovered",
        "harnessHome": harness,
        "gaRoot": ga_root,
        "gaRootMode": mode,
    }))?;
    let manifest: Manifest = serde_json::from_slice(&raw)?;
    stage_import(&data, &manifest, &raw)
}

fn stage_import(data: &Path, manifest: &Manifest, raw: &[u8]) -> Result<()> {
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
    fs::write(staged_data.join(RECEIPT), raw)?;
    publish(&staged_data, &destination)?;
    Ok(())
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

/// Mirrors the Electron shell's directory resolution (desktop/src/backend.js) closely enough to
/// find its harness data and GenericAgent checkout without the shell's cooperation.
mod discover {
    use serde_json::Value;
    use std::{
        fs,
        path::{Path, PathBuf},
    };

    fn is_ga_root(dir: &Path) -> bool {
        dir.join("agentmain.py").is_file()
    }

    fn non_empty_dir(dir: &Path) -> bool {
        fs::read_dir(dir).map(|mut it| it.next().is_some()).unwrap_or(false)
    }

    #[cfg(windows)]
    fn install_dirs() -> Vec<PathBuf> {
        use std::os::windows::process::CommandExt;
        let mut dirs = Vec::new();
        for root in ["HKCU", "HKLM"] {
            let out = std::process::Command::new("reg")
                .args([
                    "query",
                    &format!(r"{root}\Software\Microsoft\Windows\CurrentVersion\Uninstall"),
                    "/s",
                    "/v",
                    "InstallLocation",
                ])
                .creation_flags(0x08000000)
                .output();
            let Ok(out) = out else { continue };
            for line in String::from_utf8_lossy(&out.stdout).lines() {
                let Some((_, value)) = line.split_once("REG_SZ") else { continue };
                let dir = PathBuf::from(value.trim().trim_matches('"'));
                if dir.join("ga-harness-desktop.exe").is_file() {
                    dirs.push(dir);
                }
            }
        }
        // The default per-user location also covers an uninstalled shell whose data was kept.
        if let Some(local) = std::env::var_os("LOCALAPPDATA") {
            dirs.push(PathBuf::from(local).join("Programs").join("ga-harness-desktop"));
        }
        dirs.retain(|dir| dir.is_dir());
        dirs
    }

    #[cfg(not(windows))]
    fn install_dirs() -> Vec<PathBuf> {
        Vec::new()
    }

    /// Returns (harness home, GenericAgent root, root mode) when a usable Electron profile exists.
    pub fn electron(home: &Path, config: &Path) -> Option<(PathBuf, PathBuf, &'static str)> {
        let user_data = config.join("@ga-harness").join("desktop");
        let settings: Value = fs::read(user_data.join("desktop.json"))
            .ok()
            .and_then(|raw| serde_json::from_slice(&raw).ok())
            .unwrap_or(Value::Null);
        let installs = install_dirs();
        let install = installs
            .iter()
            .find(|dir| dir.join("data").is_dir() || is_ga_root(&dir.join("GenericAgent")))
            .cloned();
        if !user_data.is_dir() && install.is_none() {
            return None;
        }

        let configured_home = settings
            .pointer("/env/GAH_HOME")
            .and_then(Value::as_str)
            .filter(|s| !s.trim().is_empty())
            .map(PathBuf::from);
        let program_data = install
            .as_ref()
            .map(|dir| dir.join("data"))
            .filter(|dir| non_empty_dir(dir) && !dir.join(".gah-migrating").exists());
        let harness = configured_home
            .or(program_data)
            .unwrap_or_else(|| home.join(".ga-harness"));
        if !harness.join("sessions").is_dir() {
            return None;
        }

        let configured_root = settings
            .get("ga_root")
            .and_then(Value::as_str)
            .filter(|s| !s.trim().is_empty() && *s != "bundled")
            .map(PathBuf::from)
            .filter(|dir| is_ga_root(dir));
        let bundled = install
            .as_ref()
            .map(|dir| dir.join("GenericAgent"))
            .into_iter()
            .chain(std::iter::once(user_data.join("GenericAgent")))
            .find(|dir| is_ga_root(dir));
        match (configured_root, bundled) {
            (Some(root), _) => {
                // A checkout inside the Electron install/profile goes away with that shell.
                let owned = install.as_ref().is_some_and(|dir| root.starts_with(dir))
                    || root.starts_with(&user_data);
                Some((harness, root, if owned { "copy" } else { "reuse" }))
            }
            (None, Some(root)) => Some((harness, root, "copy")),
            (None, None) => None,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::collections::BTreeMap;

    fn write(path: &Path, body: &str) {
        fs::create_dir_all(path.parent().unwrap()).unwrap();
        fs::write(path, body).unwrap();
    }

    fn snapshot(dir: &Path) -> BTreeMap<PathBuf, Vec<u8>> {
        fn walk(base: &Path, dir: &Path, out: &mut BTreeMap<PathBuf, Vec<u8>>) {
            for entry in fs::read_dir(dir).unwrap() {
                let path = entry.unwrap().path();
                if path.is_dir() {
                    walk(base, &path, out);
                } else {
                    out.insert(path.strip_prefix(base).unwrap().to_path_buf(), fs::read(&path).unwrap());
                }
            }
        }
        let mut out = BTreeMap::new();
        walk(dir, dir, &mut out);
        out
    }

    /// Electron profile with sessions, plugins, uploads and a GenericAgent root carrying user state.
    fn electron_fixture(base: &Path) -> (PathBuf, PathBuf) {
        let harness = base.join("electron/data");
        write(&harness.join("sessions/sessions.sqlite3"), "sessions-db");
        write(&harness.join("sessions/worldline.db"), "worldline-db");
        write(&harness.join("plugins/my-plugin/plugin.toml"), "name = 'my-plugin'");
        write(&harness.join("uploads/20261202/a.png"), "png");
        write(&harness.join("config.toml"), "[ui]");
        let root = base.join("electron/GenericAgent");
        write(&root.join("agentmain.py"), "print('ga')");
        write(&root.join("mykey.py"), "dummy_key = 'fixture'");
        write(&root.join("memory/global_mem.txt"), "memory");
        write(&root.join("temp/projects/demo/notes.md"), "project");
        write(&root.join(".git/HEAD"), "ref: refs/heads/main");
        write(&root.join("__pycache__/agentmain.cpython-312.pyc"), "bytecode");
        write(&root.join("memory/__pycache__/x.pyc"), "bytecode");
        (harness.canonicalize().unwrap(), root.canonicalize().unwrap())
    }

    fn manifest(harness: &Path, root: &Path, mode: RootMode) -> Manifest {
        Manifest {
            schema: 1,
            source: "gah-electron".into(),
            id: "test".into(),
            harness_home: harness.to_path_buf(),
            ga_root: root.to_path_buf(),
            ga_root_mode: mode,
        }
    }

    #[test]
    fn copy_import_keeps_all_user_data_and_leaves_source_untouched() {
        let tmp = tempfile::tempdir().unwrap();
        let (harness, root) = electron_fixture(tmp.path());
        let before = (snapshot(&harness), snapshot(&root));
        let data = tmp.path().join("tauri/app-data");
        stage_import(&data, &manifest(&harness, &root, RootMode::Copy), b"receipt").unwrap();

        // Source is byte-for-byte unchanged.
        assert_eq!(before, (snapshot(&harness), snapshot(&root)));
        // Harness data is copied completely.
        assert_eq!(snapshot(&data.join("data")), before.0);
        // GenericAgent copy keeps keys, memory, workspaces and git, dropping only bytecode.
        let copied = snapshot(&data.join("GenericAgent"));
        let expected: BTreeMap<_, _> = before
            .1
            .into_iter()
            .filter(|(path, _)| !path.components().any(|c| c.as_os_str() == "__pycache__"))
            .collect();
        assert_eq!(copied, expected);
        for kept in ["mykey.py", "temp/projects/demo/notes.md", ".git/HEAD", "memory/global_mem.txt"] {
            assert!(data.join("GenericAgent").join(kept).is_file(), "{kept} missing");
        }
        let settings: serde_json::Value =
            serde_json::from_slice(&fs::read(data.join("desktop.json")).unwrap()).unwrap();
        let custom = settings["custom"].as_str().unwrap();
        assert_eq!(
            Path::new(custom).canonicalize().unwrap(),
            data.join("GenericAgent").canonicalize().unwrap()
        );
        assert_eq!(fs::read(data.join(RECEIPT)).unwrap(), b"receipt");
        // No staging directory is left next to the published data.
        let leftovers: Vec<_> = fs::read_dir(data.parent().unwrap())
            .unwrap()
            .map(|e| e.unwrap().file_name())
            .filter(|n| n.to_string_lossy().starts_with(".gah-import-"))
            .collect();
        assert!(leftovers.is_empty(), "{leftovers:?}");
    }

    #[test]
    fn reuse_import_points_at_original_root_without_copying() {
        let tmp = tempfile::tempdir().unwrap();
        let (harness, root) = electron_fixture(tmp.path());
        let data = tmp.path().join("tauri/app-data");
        stage_import(&data, &manifest(&harness, &root, RootMode::Reuse), b"r").unwrap();
        assert!(!data.join("GenericAgent").exists());
        let settings: serde_json::Value =
            serde_json::from_slice(&fs::read(data.join("desktop.json")).unwrap()).unwrap();
        assert_eq!(Path::new(settings["custom"].as_str().unwrap()), root);
        assert!(root.join("mykey.py").is_file());
    }

    #[test]
    fn failed_import_publishes_nothing() {
        let tmp = tempfile::tempdir().unwrap();
        let (harness, root) = electron_fixture(tmp.path());
        fs::remove_file(root.join("agentmain.py")).unwrap();
        let data = tmp.path().join("tauri/app-data");
        assert!(stage_import(&data, &manifest(&harness, &root, RootMode::Copy), b"r").is_err());
        assert!(!data.exists());
        assert!(harness.join("sessions/sessions.sqlite3").is_file());
    }

    #[test]
    fn destination_inside_source_is_rejected() {
        let tmp = tempfile::tempdir().unwrap();
        let (harness, root) = electron_fixture(tmp.path());
        let data = harness.join("nested/app-data");
        assert!(stage_import(&data, &manifest(&harness, &root, RootMode::Copy), b"r").is_err());
        assert!(!data.exists());
    }

    #[test]
    fn discover_uses_configured_home_and_copies_profile_owned_root() {
        let tmp = tempfile::tempdir().unwrap();
        let (harness, _) = electron_fixture(tmp.path());
        let config = tmp.path().join("config");
        let user_data = config.join("@ga-harness/desktop");
        let owned = user_data.join("GenericAgent");
        write(&owned.join("agentmain.py"), "");
        let settings = serde_json::json!({"env": {"GAH_HOME": harness}, "ga_root": owned});
        write(&user_data.join("desktop.json"), &settings.to_string());
        let (h, r, mode) = discover::electron(&tmp.path().join("home"), &config).unwrap();
        assert_eq!((h, r, mode), (harness, owned, "copy"));
    }

    #[test]
    fn discover_reuses_external_root_and_skips_profiles_without_sessions() {
        let tmp = tempfile::tempdir().unwrap();
        let (harness, root) = electron_fixture(tmp.path());
        let config = tmp.path().join("config");
        let user_data = config.join("@ga-harness/desktop");
        let settings = serde_json::json!({"env": {"GAH_HOME": harness}, "ga_root": root});
        write(&user_data.join("desktop.json"), &settings.to_string());
        let found = discover::electron(&tmp.path().join("home"), &config).unwrap();
        assert_eq!(found, (harness.clone(), root.clone(), "reuse"));

        fs::rename(harness.join("sessions"), harness.join("sessions-moved")).unwrap();
        assert!(discover::electron(&tmp.path().join("home"), &config).is_none());
    }
}
