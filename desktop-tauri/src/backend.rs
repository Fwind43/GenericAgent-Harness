use serde::{Deserialize, Serialize};
use std::{
    env, fs,
    path::{Path, PathBuf},
    process::{Child, Command, Stdio},
    thread,
    time::{Duration, Instant},
};

#[derive(Clone, Default, Serialize)]
pub struct StartupStatus {
    pub stage: String,
    pub detail: String,
    pub error: Option<String>,
    pub configure: bool,
    pub log_file: String,
}

#[derive(Deserialize)]
pub struct Ready {
    pub url: String,
    pub pid: u32,
}

pub struct Backend {
    child: Child,
    pub ready_file: PathBuf,
    pub progress_file: PathBuf,
    pub log_file: PathBuf,
    pub token: String,
}

fn load_token(file: &Path) -> Result<String, String> {
    if let Ok(token) = fs::read_to_string(file) {
        if !token.trim().is_empty() {
            return Ok(token.trim().into());
        }
    }
    let mut bytes = [0u8; 32];
    getrandom::fill(&mut bytes).map_err(|e| e.to_string())?;
    let token: String = bytes.iter().map(|b| format!("{b:02x}")).collect();
    fs::write(file, &token).map_err(|e| e.to_string())?;
    Ok(token)
}

pub fn hide_console(command: &mut Command) {
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        command.creation_flags(0x08000000);
    }
    #[cfg(not(windows))]
    let _ = command;
}

impl Backend {
    pub fn start(paths: &crate::install::Paths, repo: std::path::PathBuf) -> Result<Self, String> {
        let app_data = &paths.data;
        let selected = paths.selection()?;
        if !repo
            .join("ga_harness/plugins/ui-web/dist/index.html")
            .is_file()
        {
            return Err("请先构建 React 界面，或重新安装桌面应用。".into());
        }
        let ga = selected
            .path
            .ok_or("未找到 GenericAgent，请从启动页选择目录。")?;
        let python = paths.python();
        let home = paths.home();
        let run_dir = app_data.join("run");
        let logs = app_data.join("logs");
        for path in [&home, &run_dir, &logs] {
            fs::create_dir_all(path).map_err(|e| e.to_string())?;
        }
        let token_file = app_data.join("backend-token");
        let token = load_token(&token_file)?;
        let ready_file = run_dir.join(format!("backend-{}.json", std::process::id()));
        let progress_file = ready_file.with_extension("progress.json");
        let log_file = logs.join("backend.log");
        for file in [&ready_file, &progress_file] {
            if file.exists() {
                fs::remove_file(file).map_err(|e| e.to_string())?;
            }
        }
        let log = fs::OpenOptions::new()
            .create(true)
            .append(true)
            .open(&log_file)
            .map_err(|e| e.to_string())?;
        let stderr = log.try_clone().map_err(|e| e.to_string())?;
        let mut command = Command::new(python);
        command
            .args(["-m", "ga_harness.cli", "run", "--ui", "web", "--ga-root"])
            .arg(ga)
            .current_dir(&repo);
        // A parent agent can carry another session's paths and plugin overrides.
        for (key, _) in env::vars_os() {
            if key.to_string_lossy().starts_with("GAH_") {
                command.env_remove(key);
            }
        }
        let python_paths = [repo];
        for key in ["PYTHONHOME", "PYTHONSTARTUP", "VIRTUAL_ENV"] {
            command.env_remove(key);
        }
        command
            .env(
                "PYTHONPATH",
                env::join_paths(python_paths).map_err(|e| e.to_string())?,
            )
            .env("PYTHONUNBUFFERED", "1")
            .env("PYTHONIOENCODING", "utf-8")
            .env("PYTHONNOUSERSITE", "1")
            .env("GAH_HOME", home)
            // The Electron import receipt stays in AppData when the home lives elsewhere.
            .env("GAH_IMPORT_RECEIPT", app_data.join(".electron-handoff"))
            .env("GAH_LOG_DIR", &logs)
            .env("GAH_WEB_HOST", "127.0.0.1")
            .env("GAH_WEB_PORT", "0")
            .env("GAH_WEB_OPEN_BROWSER", "0")
            .env("GAH_WEB_TOKEN", &token)
            .env("GAH_WEB_TOKEN_FILE", token_file)
            .env("GAH_WEB_READY_FILE", &ready_file)
            .env("GAH_STARTUP_PROGRESS_FILE", &progress_file)
            .env("GAH_WEB_EXIT_ON_STDIN_EOF", "1")
            .stdin(Stdio::piped())
            .stdout(log)
            .stderr(stderr);
        #[cfg(unix)]
        {
            use std::os::unix::process::CommandExt;
            command.process_group(0);
        }
        hide_console(&mut command);
        let child = command
            .spawn()
            .map_err(|e| format!("启动 Python 失败，{e}"))?;
        Ok(Self {
            child,
            ready_file,
            progress_file,
            log_file,
            token,
        })
    }

    pub fn check_running(&mut self) -> Result<(), String> {
        match self.child.try_wait().map_err(|e| e.to_string())? {
            Some(status) => Err(format!("Python 后端已退出，{status}")),
            None => Ok(()),
        }
    }

    pub fn ready(&self) -> Option<Ready> {
        serde_json::from_slice(&fs::read(&self.ready_file).ok()?).ok()
    }

    pub fn stop(&mut self) {
        // Closing this pipe also reaches the GA interpreter after launcher re-exec.
        drop(self.child.stdin.take());
        let deadline = Instant::now() + Duration::from_secs(5);
        while Instant::now() < deadline {
            if matches!(self.child.try_wait(), Ok(Some(_))) {
                self.remove_runtime_files();
                return;
            }
            thread::sleep(Duration::from_millis(50));
        }
        #[cfg(windows)]
        {
            let mut command = Command::new("taskkill");
            command.args(["/PID", &self.child.id().to_string(), "/T", "/F"]);
            hide_console(&mut command);
            let _ = command.output();
        }
        #[cfg(unix)]
        {
            let _ = Command::new("kill")
                .args(["-KILL", "--", &format!("-{}", self.child.id())])
                .status();
        }
        let _ = self.child.kill();
        let _ = self.child.wait();
        self.remove_runtime_files();
    }

    fn remove_runtime_files(&self) {
        let _ = fs::remove_file(&self.ready_file);
        let _ = fs::remove_file(&self.progress_file);
    }
}

impl Drop for Backend {
    fn drop(&mut self) {
        self.stop();
    }
}
