//! Packaged resources are read-only. Workspaces, GA state and update state are per-user.
use serde::{Deserialize, Serialize};
use std::{
    env, fs,
    io::Write,
    path::{Path, PathBuf},
    sync::Mutex,
};
use tauri::Manager;

pub struct Paths {
    /// Per-user AppData folder: desktop.json, import receipt, update state.
    pub data: PathBuf,
    /// Harness data (`GAH_HOME`) and the bundled GenericAgent copy. In a writable Windows
    /// install these live next to the program; see `install_root`.
    home_dir: PathBuf,
    ga_dir: PathBuf,
    pub resources: PathBuf,
    pub settings: Mutex<Settings>,
    pub running: Mutex<Option<Selection>>,
}

#[derive(Clone, Default, Serialize, Deserialize)]
#[serde(default, rename_all = "camelCase")]
pub struct Settings {
    pub custom: Option<PathBuf>,
    pub bundled: bool,
    pub language: String,
    pub auto_check: Option<bool>,
    pub mirror: String,
    /// Folder that last held `data` and `GenericAgent`, so a reinstall into another
    /// directory moves them along instead of starting empty.
    pub root: Option<PathBuf>,
}

#[derive(Clone, Serialize)]
pub struct Selection {
    pub path: Option<PathBuf>,
    pub source: Option<&'static str>,
}

fn valid(path: &Path) -> bool {
    path.join("agentmain.py").is_file()
}

const EMPTY_MYKEY: &str = "\
# GenericAgent model configuration.
# Add models in GenericAgent-Harness: Settings > Models (they are written to this file).
";

/// Ensure the bundled GenericAgent copy has a writable `mykey.py` without overwriting any
/// existing user configuration (or shadowing an explicit `mykey.json`).
fn ensure_mykey(dir: &Path) -> std::io::Result<()> {
    let path = dir.join("mykey.py");
    if path.exists() || dir.join("mykey.json").exists() {
        return Ok(());
    }
    match fs::OpenOptions::new()
        .write(true)
        .create_new(true)
        .open(&path)
    {
        Ok(mut file) => file.write_all(EMPTY_MYKEY.as_bytes()),
        Err(err) if err.kind() == std::io::ErrorKind::AlreadyExists => Ok(()),
        Err(err) => Err(err),
    }
}

fn copy_source(from: &Path, to: &Path) -> std::io::Result<()> {
    fs::create_dir_all(to)?;
    for entry in fs::read_dir(from)? {
        let entry = entry?;
        if ["mykey.py", "temp", "__pycache__", ".git"]
            .iter()
            .any(|s| entry.file_name() == *s)
        {
            continue;
        }
        let kind = entry.file_type()?;
        let dest = to.join(entry.file_name());
        if kind.is_dir() {
            copy_source(&entry.path(), &dest)?;
        } else if kind.is_file() {
            fs::copy(entry.path(), dest)?;
        }
    }
    Ok(())
}

/// Marker in the harness home naming the GenericAgent folder chats were keyed by before the
/// bundled copy moved; `ga_harness.paths` inherits that history once.
pub const RELOCATED_FROM: &str = ".relocated-from";

/// Where the data and bundled GenericAgent belong: the install directory of a packaged Windows
/// build when the current user can write there, otherwise the AppData folder.
fn install_root(data: &Path, resources: &Path) -> PathBuf {
    if !cfg!(windows) || !resources.join("py/ga_harness/cli.py").is_file() {
        return data.to_owned();
    }
    let Some(dir) = env::current_exe()
        .ok()
        .and_then(|exe| exe.parent().map(Path::to_path_buf))
    else {
        return data.to_owned();
    };
    // Never share a folder with the Electron install, whose uninstaller removes it.
    if dir.join("ga-harness-desktop.exe").exists()
        || dir.join("Uninstall ga-harness-desktop.exe").exists()
    {
        return data.to_owned();
    }
    match tempfile::NamedTempFile::new_in(&dir) {
        Ok(_) => dir,
        Err(_) => data.to_owned(),
    }
}

fn copy_all(from: &Path, to: &Path) -> std::io::Result<()> {
    fs::create_dir(to)?;
    for entry in fs::read_dir(from)? {
        let entry = entry?;
        let kind = entry.file_type()?;
        let dest = to.join(entry.file_name());
        if kind.is_dir() {
            copy_all(&entry.path(), &dest)?;
        } else if kind.is_file() {
            fs::copy(entry.path(), dest)?;
        } else {
            return Err(std::io::Error::other(format!(
                "cannot copy link {}",
                entry.path().display()
            )));
        }
    }
    Ok(())
}

/// Resolve one folder that moved from `old` to `new`. The old folder is only ever renamed:
/// on the same volume it becomes `new`; across volumes a complete copy is committed first and
/// the old folder is kept as `<name>.moved-<time>`. Any failure keeps using `old` unchanged.
fn place(old: &Path, new: &Path) -> PathBuf {
    if old == new || !old.exists() {
        return new.to_owned();
    }
    if new.exists() {
        // Never pick an unrelated folder over the one in use; leave both untouched.
        return old.to_owned();
    }
    let err = match fs::rename(old, new) {
        Ok(()) => return new.to_owned(),
        Err(err) => err,
    };
    // Only a cross-volume move is copied; a locked folder (still in use) stays where it is.
    let cross_volume = matches!(err.raw_os_error(), Some(17) | Some(18));
    let (Some(parent), Some(name)) = (new.parent(), new.file_name()) else {
        return old.to_owned();
    };
    if !cross_volume {
        return old.to_owned();
    }
    let name = name.to_string_lossy();
    let staging = parent.join(format!(".{name}.relocating"));
    let _ = fs::remove_dir_all(&staging);
    if copy_all(old, &staging)
        .and_then(|()| fs::rename(&staging, new))
        .is_err()
    {
        let _ = fs::remove_dir_all(&staging);
        return old.to_owned();
    }
    let stamp = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_secs())
        .unwrap_or(0);
    let _ = fs::rename(old, old.with_file_name(format!("{name}.moved-{stamp}")));
    new.to_owned()
}

fn same_path(a: &Path, b: &Path) -> bool {
    let norm = |p: &Path| {
        let s = p.to_string_lossy().replace('/', "\\");
        s.trim_start_matches("\\\\?\\")
            .trim_end_matches('\\')
            .to_lowercase()
    };
    norm(a) == norm(b)
}

/// On Windows, seed a fresh profile from the legacy Electron preferences.
fn electron_settings() -> Settings {
    let mut settings = Settings::default();
    let Some(appdata) = env::var_os("APPDATA") else {
        return settings;
    };
    let file = PathBuf::from(appdata).join("@ga-harness/desktop/desktop.json");
    let Some(old) = fs::read(file)
        .ok()
        .and_then(|b| serde_json::from_slice::<serde_json::Value>(&b).ok())
    else {
        return settings;
    };
    if let Some(root) = old
        .get("ga_root")
        .and_then(|v| v.as_str())
        .map(PathBuf::from)
    {
        // Electron's bundled copy lives in its install dir, which the installer removes.
        let bundled = root
            .components()
            .any(|c| c.as_os_str().eq_ignore_ascii_case("ga-harness-desktop"));
        if valid(&root) && !bundled {
            settings.custom = Some(root);
        }
    }
    if let Some(mirror) = old.pointer("/update/mirror").and_then(|v| v.as_str()) {
        settings.mirror = mirror.to_owned();
    }
    settings
}

impl Paths {
    pub fn new(app: &tauri::AppHandle) -> Result<Self, Box<dyn std::error::Error>> {
        let data = app.path().app_local_data_dir()?;
        fs::create_dir_all(&data)?;
        let config = data.join("desktop.json");
        let settings = match fs::read(&config) {
            Ok(bytes) => serde_json::from_slice(&bytes)?,
            Err(err) if err.kind() == std::io::ErrorKind::NotFound => electron_settings(),
            Err(err) => return Err(err.into()),
        };
        let resources = app.path().resource_dir()?.join("runtime");
        let root = install_root(&data, &resources);
        let prev = settings
            .root
            .clone()
            .filter(|p| p.is_dir())
            .unwrap_or_else(|| data.clone());
        let home_dir = place(&prev.join("data"), &root.join("data"));
        let old_ga = prev.join("GenericAgent");
        let new_ga = root.join("GenericAgent");
        let had_old_ga = old_ga.is_dir() && !new_ga.exists() && !same_path(&old_ga, &new_ga);
        // Chats are keyed by the GenericAgent folder. Record the old one *before* moving so a
        // crash mid-move cannot orphan them; Python ignores it unless `to` is the live root.
        // If the record cannot be written, keep GenericAgent where it is rather than risk it.
        let recorded = had_old_ga && {
            let home = env::var_os("GAH_TAURI_HOME")
                .map(PathBuf::from)
                .unwrap_or_else(|| home_dir.clone());
            serde_json::to_vec_pretty(&serde_json::json!({ "gaRoot": old_ga, "to": new_ga }))
                .ok()
                .is_some_and(|body| {
                    fs::create_dir_all(&home).is_ok()
                        && fs::write(home.join(RELOCATED_FROM), body).is_ok()
                })
        };
        let ga_dir = if had_old_ga && !recorded {
            old_ga.clone()
        } else {
            place(&old_ga, &new_ga)
        };
        let settled = home_dir == root.join("data") && ga_dir == root.join("GenericAgent");
        let paths = Self {
            data,
            home_dir,
            ga_dir,
            resources,
            settings: Mutex::new(settings),
            running: Mutex::new(None),
        };
        if settled && paths.settings.lock().unwrap().root.as_ref() != Some(&root) {
            // Best effort: without it the next launch finds the old folders gone and keeps `root`.
            let _ = paths.save(|s| s.root = Some(root.clone()));
        }
        if had_old_ga && paths.ga_dir != old_ga {
            let custom = paths.settings.lock().unwrap().custom.clone();
            if custom.is_some_and(|c| same_path(&c, &old_ga))
                && !valid(&old_ga)
                && valid(&paths.ga_dir)
            {
                let moved = paths.ga_dir.clone();
                paths.save(|s| s.custom = Some(moved))?;
            }
        }
        Ok(paths)
    }
    pub fn settings_file(&self) -> PathBuf {
        self.data.join("desktop.json")
    }
    pub fn save(&self, change: impl FnOnce(&mut Settings)) -> Result<(), String> {
        let mut current = self.settings.lock().unwrap();
        let mut next = current.clone();
        change(&mut next);
        let mut pending = tempfile::NamedTempFile::new_in(&self.data).map_err(|e| e.to_string())?;
        serde_json::to_writer_pretty(&mut pending, &next).map_err(|e| e.to_string())?;
        pending.flush().map_err(|e| e.to_string())?;
        pending.as_file().sync_all().map_err(|e| e.to_string())?;
        pending
            .persist(self.settings_file())
            .map_err(|e| e.to_string())?;
        *current = next;
        Ok(())
    }
    pub fn packaged(&self) -> bool {
        self.resources.join("py/ga_harness/cli.py").is_file()
    }
    fn repo(&self) -> PathBuf {
        env::var_os("GAH_TAURI_REPO")
            .map(PathBuf::from)
            .unwrap_or_else(|| {
                Path::new(env!("CARGO_MANIFEST_DIR"))
                    .parent()
                    .unwrap()
                    .to_owned()
            })
    }
    pub fn code_dir(&self) -> PathBuf {
        if self.packaged() {
            self.resources.join("py")
        } else {
            self.repo()
        }
    }
    pub fn python(&self) -> PathBuf {
        if let Some(p) = env::var_os("GAH_TAURI_PYTHON") {
            return p.into();
        }
        if self.packaged() {
            self.resources.join(if cfg!(windows) {
                "python/python.exe"
            } else {
                "python/bin/python3"
            })
        } else {
            self.repo().join(if cfg!(windows) {
                ".venv/Scripts/python.exe"
            } else {
                ".venv/bin/python"
            })
        }
    }
    pub fn home(&self) -> PathBuf {
        env::var_os("GAH_TAURI_HOME")
            .map(PathBuf::from)
            .unwrap_or_else(|| self.home_dir.clone())
    }
    pub fn bundled_dir(&self) -> PathBuf {
        self.ga_dir.clone()
    }
    pub fn bundled_available(&self) -> bool {
        valid(&self.bundled_dir()) || valid(&self.resources.join("py/genericagent"))
    }
    pub fn locked() -> bool {
        env::var_os("GAH_TAURI_GA_ROOT").is_some()
    }
    pub fn choose(&self, path: PathBuf) -> Result<(), String> {
        if Self::locked() {
            return Err("GAH_TAURI_GA_ROOT is set".into());
        }
        if !valid(&path) {
            return Err("所选目录缺少 agentmain.py。".into());
        }
        self.save(|s| {
            s.custom = Some(path);
            s.bundled = false;
        })
    }
    pub fn selection(&self) -> Result<Selection, String> {
        let selected = self.next();
        if selected.source == Some("bundled") {
            let destination = self.bundled_dir();
            if !valid(&destination) {
                if destination.exists() {
                    return Err(format!("请检查已有目录：{}", destination.display()));
                }
                let parent = destination.parent().unwrap_or(&self.data);
                let temp = tempfile::tempdir_in(parent).map_err(|e| e.to_string())?;
                let copy = temp.path().join("GenericAgent");
                copy_source(&self.resources.join("py/genericagent"), &copy)
                    .map_err(|e| e.to_string())?;
                ensure_mykey(&copy).map_err(|e| e.to_string())?;
                fs::rename(copy, &destination).map_err(|e| e.to_string())?;
            }
            ensure_mykey(&destination).map_err(|e| e.to_string())?;
        }
        if let Some(ref path) = selected.path {
            if !valid(path) {
                return Err(format!(
                    "GenericAgent 目录缺少 agentmain.py：{}",
                    path.display()
                ));
            }
        }
        Ok(selected)
    }
    pub fn next(&self) -> Selection {
        let s = self.settings.lock().unwrap();
        let pick = |path, source| Selection {
            path: Some(path),
            source: Some(source),
        };
        if let Some(path) = env::var_os("GAH_TAURI_GA_ROOT") {
            return pick(path.into(), "GAH_TAURI_GA_ROOT");
        }
        if let Some(path) = &s.custom {
            return pick(path.clone(), "desktop.json");
        }
        if !s.bundled {
            if let Some(path) = env::var_os("GA_ROOT")
                .map(PathBuf::from)
                .filter(|p| valid(p))
            {
                return pick(path, "GA_ROOT");
            }
            let home = env::var_os("GAH_HOME").map(PathBuf::from).or_else(|| {
                env::var_os(if cfg!(windows) { "USERPROFILE" } else { "HOME" })
                    .map(|p| PathBuf::from(p).join(".ga-harness"))
            });
            if let Some(path) = home
                .and_then(|p| fs::read_to_string(p.join("config.toml")).ok())
                .and_then(|s| toml::from_str::<toml::Value>(&s).ok())
                .and_then(|v| v.get("ga_root")?.as_str().map(PathBuf::from))
                .filter(|p| valid(p))
            {
                return pick(path, "config.toml");
            }
        }
        if self.bundled_available() {
            pick(self.bundled_dir(), "bundled")
        } else {
            Selection {
                path: None,
                source: None,
            }
        }
    }
    pub fn info(&self) -> serde_json::Value {
        let next = self.next();
        let s = self.settings.lock().unwrap();
        serde_json::json!({"running": *self.running.lock().unwrap(), "next": next, "choice": if s.custom.is_some() { "custom" } else if s.bundled { "bundled" } else { "auto" }, "bundledDir": self.bundled_dir(), "bundledAvailable": self.bundled_available(), "locked": Self::locked(), "settingsFile": self.settings_file(), "dataDir": {"path": self.home(),"source": if env::var_os("GAH_TAURI_HOME").is_some() { "env" } else { "home" }}})
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn test_paths(root: &Path) -> Paths {
        let data = root.join("data");
        let resources = root.join("resources");
        fs::create_dir_all(&data).unwrap();
        fs::create_dir_all(resources.join("py/genericagent")).unwrap();
        fs::write(
            resources.join("py/genericagent/agentmain.py"),
            "# bundled agentmain\n",
        )
        .unwrap();
        Paths {
            data: data.clone(),
            home_dir: data.join("home"),
            ga_dir: data.join("GenericAgent"),
            resources,
            settings: Mutex::new(Settings {
                bundled: true,
                ..Settings::default()
            }),
            running: Mutex::new(None),
        }
    }

    #[test]
    fn bundled_selection_seeds_empty_mykey_on_fresh_copy() {
        let dir = tempfile::tempdir().unwrap();
        let paths = test_paths(dir.path());
        // Even if the packaged source somehow had a mykey.py, copy_source skips it
        // and seeds EMPTY_MYKEY instead of leaking it.
        fs::write(
            paths.resources.join("py/genericagent/mykey.py"),
            "leaked = True\n",
        )
        .unwrap();

        let sel = paths.selection().unwrap();
        assert_eq!(sel.source, Some("bundled"));
        let mykey = paths.bundled_dir().join("mykey.py");
        assert!(mykey.is_file());
        assert_eq!(fs::read_to_string(&mykey).unwrap(), EMPTY_MYKEY);
    }

    #[test]
    fn bundled_selection_backfills_missing_mykey_without_overwriting_existing() {
        let dir = tempfile::tempdir().unwrap();
        let paths = test_paths(dir.path());
        let ga = paths.bundled_dir();
        fs::create_dir_all(&ga).unwrap();
        fs::write(ga.join("agentmain.py"), "# existing copy\n").unwrap();

        paths.selection().unwrap();
        let mykey = ga.join("mykey.py");
        assert_eq!(fs::read_to_string(&mykey).unwrap(), EMPTY_MYKEY);

        let user_cfg = "native_oai_config_user = {'model': 'gpt-5'}\n";
        fs::write(&mykey, user_cfg).unwrap();
        paths.selection().unwrap();
        assert_eq!(fs::read_to_string(&mykey).unwrap(), user_cfg);
    }

    #[test]
    fn ensure_mykey_does_not_shadow_mykey_json() {
        let dir = tempfile::tempdir().unwrap();
        fs::write(dir.path().join("mykey.json"), "{}\n").unwrap();
        ensure_mykey(dir.path()).unwrap();
        assert!(!dir.path().join("mykey.py").exists());
    }
}
