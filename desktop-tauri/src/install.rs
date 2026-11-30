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
    pub data: PathBuf,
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
}

#[derive(Clone, Serialize)]
pub struct Selection {
    pub path: Option<PathBuf>,
    pub source: Option<&'static str>,
}

fn valid(path: &Path) -> bool {
    path.join("agentmain.py").is_file()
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

/// First launch after replacing the Electron build: carry over its GA root and mirror.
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
    if let Some(root) = old.get("ga_root").and_then(|v| v.as_str()).map(PathBuf::from) {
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
        Ok(Self {
            data,
            resources: app.path().resource_dir()?.join("runtime"),
            settings: Mutex::new(settings),
            running: Mutex::new(None),
        })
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
            .unwrap_or_else(|| self.data.join("data"))
    }
    pub fn bundled_dir(&self) -> PathBuf {
        self.data.join("GenericAgent")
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
                let temp = tempfile::tempdir_in(&self.data).map_err(|e| e.to_string())?;
                let copy = temp.path().join("GenericAgent");
                copy_source(&self.resources.join("py/genericagent"), &copy)
                    .map_err(|e| e.to_string())?;
                fs::rename(copy, destination).map_err(|e| e.to_string())?;
            }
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
