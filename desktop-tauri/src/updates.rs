use crate::{bridge, install::Paths};
use semver::Version;
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{
    fs,
    io::{self, Read},
    path::{Component, Path, PathBuf},
    sync::{
        atomic::{AtomicBool, Ordering},
        Mutex,
    },
    time::{Duration, SystemTime, UNIX_EPOCH},
};
use tauri::{AppHandle, Manager};
use tauri_plugin_updater::UpdaterExt;

const REPO: &str = "https://github.com/Fwind43/GenericAgent-Harness";
const RELEASE: &str = "https://github.com/Fwind43/GenericAgent-Harness/releases/latest";
const RELEASES_API: &str =
    "https://api.github.com/repos/Fwind43/GenericAgent-Harness/releases?per_page=15";
const LIMIT: u64 = 256 * 1024 * 1024;
const KEY: Option<&str> = option_env!("GAH_TAURI_UPDATER_PUBKEY");

/// The native updater plugin is only configured (and safe to register) in signed builds.
pub fn native_enabled() -> bool {
    KEY.is_some_and(|k| !k.trim().is_empty())
}

#[derive(Default)]
pub struct Updates {
    busy: Mutex<()>,
    view: Mutex<Value>,
    offer: Mutex<Option<Value>>,
    native: Mutex<Option<tauri_plugin_updater::Update>>,
    cancel: AtomicBool,
    running: Mutex<Option<Version>>,
    log: Mutex<Vec<Value>>,
}

const LOG_MAX: usize = 200;

fn version(s: &str) -> Option<Version> {
    Version::parse(s.trim().trim_start_matches('v')).ok()
}
fn now() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_millis() as u64
}
fn shell(app: &AppHandle) -> &Version {
    &app.package_info().version
}
fn root(paths: &Paths) -> PathBuf {
    paths.data.join("updates")
}
fn staged(paths: &Paths) -> Option<(Version, PathBuf)> {
    let v = version(&fs::read_to_string(root(paths).join("next")).ok()?)?;
    let dir = root(paths).join(v.to_string());
    (dir.join("ga_harness/cli.py").is_file()
        && dir
            .join("ga_harness/plugins/ui-web/dist/index.html")
            .is_file())
    .then_some((v, dir))
}

pub fn code(app: &AppHandle) -> Option<(Version, PathBuf)> {
    let paths = app.state::<Paths>();
    if !paths.packaged() {
        return None;
    }
    staged(&paths).filter(|(v, _)| v > shell(app))
}

pub fn running(app: &AppHandle, v: Option<Version>) {
    *app.state::<Updates>().running.lock().unwrap() = v;
}

pub fn reject_staged(app: &AppHandle) -> Result<(), String> {
    fs::remove_file(root(&app.state::<Paths>()).join("next")).map_err(|e| e.to_string())
}

fn snapshot(app: &AppHandle) -> Value {
    let u = app.state::<Updates>();
    let paths = app.state::<Paths>();
    let settings = paths.settings.lock().unwrap().clone();
    let running = u.running.lock().unwrap().clone();
    let mut state = json!({"shellVersion":shell(app).to_string(),"codeVersion":running.as_ref().unwrap_or(shell(app)).to_string(),
        "codeSource":if running.is_some() { "update" } else if paths.packaged() { "bundled" } else { "dev" },
        "packaged":paths.packaged(),"releasesPage":RELEASE,"settingsFile":paths.settings_file(),
        "autoCheck":settings.auto_check.unwrap_or(true),"mirror":settings.mirror,
        "presets":[{"label":"GitHub","value":""},{"label":"ghfast.top","value":"https://ghfast.top/"},{"label":"gh-proxy.com","value":"https://gh-proxy.com/"}],
        "phase":"idle","kind":null,"version":null,"received":0,"total":0,"error":null,"checkedAt":null,
        "busy":false,"cancellable":false,"shellUpdate":null,"log":[]});
    if let Some(view) = u.view.lock().unwrap().as_object() {
        for (k, v) in view {
            state[k] = v.clone();
        }
    }
    state["log"] = Value::Array(u.log.lock().unwrap().clone());
    state
}

/// Append one line to the activity log shown under Settings > Updates and push the new state.
fn note(app: &AppHandle, level: &str, msg: impl Into<String>) {
    {
        let u = app.state::<Updates>();
        let mut log = u.log.lock().unwrap();
        log.push(json!({"t":now(),"level":level,"msg":msg.into()}));
        let extra = log.len().saturating_sub(LOG_MAX);
        log.drain(..extra);
    }
    set(app, json!({}));
}

fn set(app: &AppHandle, patch: Value) {
    let u = app.state::<Updates>();
    {
        let mut v = u.view.lock().unwrap();
        if !v.is_object() {
            *v = json!({});
        }
        if let Some(patch) = patch.as_object() {
            for (k, x) in patch {
                v[k] = x.clone();
            }
        }
    }
    if let Some(window) = app.get_webview_window("main") {
        bridge::emit(&window, "update:state", &snapshot(app));
    }
}

fn asset(mirror: &str, file: &str) -> Result<tauri::Url, String> {
    if file.is_empty()
        || !file
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b"-_.".contains(&b))
        || matches!(file, "." | "..")
    {
        return Err("Invalid release asset name".into());
    }
    let direct = format!("{RELEASE}/download/{file}");
    let url = if mirror.is_empty() {
        direct
    } else if mirror.contains("{url}") {
        mirror.replace("{url}", &direct)
    } else {
        format!("{}/{direct}", mirror.trim_end_matches('/'))
    };
    let url = tauri::Url::parse(&url).map_err(|e| e.to_string())?;
    if url.scheme() != "https" || !url.username().is_empty() || url.password().is_some() {
        return Err("Update URLs must use HTTPS without credentials".into());
    }
    Ok(url)
}

fn client() -> Result<reqwest::blocking::Client, String> {
    reqwest::blocking::Client::builder()
        .https_only(true)
        .timeout(Duration::from_secs(240))
        .build()
        .map_err(|e| e.to_string())
}
fn fetch(
    client: &reqwest::blocking::Client,
    mirror: &str,
    file: &str,
) -> Result<reqwest::blocking::Response, String> {
    client
        .get(asset(mirror, file)?)
        .send()
        .and_then(|r| r.error_for_status())
        .map_err(|e| e.without_url().to_string())
}

/// Stable shells read the feed of the release GitHub marks latest. Prerelease shells (betas)
/// follow the newest published release with a signed feed, prereleases included, so a beta can
/// update to the next beta without that beta becoming "latest" for everyone else.
fn native_feed(client: &reqwest::blocking::Client, shell: &Version) -> tauri::Url {
    let stable = || asset("", "tauri-latest.json").expect("static feed URL");
    if shell.pre.is_empty() {
        return stable();
    }
    let newest = client
        .get(RELEASES_API)
        .header(reqwest::header::USER_AGENT, "ga-harness-desktop")
        .header(reqwest::header::ACCEPT, "application/vnd.github+json")
        .send()
        .and_then(|r| r.error_for_status())
        .and_then(|r| r.json::<Value>())
        .ok()
        .and_then(|list| {
            list.as_array()?
                .iter()
                .filter(|r| r["draft"] != true)
                .filter(|r| {
                    r["assets"]
                        .as_array()
                        .is_some_and(|a| a.iter().any(|x| x["name"] == "tauri-latest.json"))
                })
                .filter_map(|r| {
                    let tag = r["tag_name"].as_str()?;
                    Some((version(tag)?, tag.to_string()))
                })
                .max_by(|a, b| a.0.cmp(&b.0))
        });
    match newest {
        Some((_, tag))
            if tag
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || b"-_.".contains(&b)) =>
        {
            tauri::Url::parse(&format!("{REPO}/releases/download/{tag}/tauri-latest.json"))
                .unwrap_or_else(|_| stable())
        }
        _ => stable(),
    }
}

fn check(app: &AppHandle) -> Result<(), String> {
    let p = app.state::<Paths>();
    let u = app.state::<Updates>();
    if !p.packaged() {
        return Err("Updates are available only in packaged builds".into());
    }
    set(
        app,
        json!({"phase":"checking","kind":null,"error":null,"version":null,"shellUpdate":null,"received":0,"total":0}),
    );
    *u.offer.lock().unwrap() = None;
    *u.native.lock().unwrap() = None;
    let mirror = p.settings.lock().unwrap().mirror.clone();
    note(
        app,
        "info",
        if mirror.is_empty() {
            "Checking update.json on GitHub".to_string()
        } else {
            format!("Checking update.json via mirror {mirror}")
        },
    );
    let client = client()?;
    let info: Value =
        serde_json::from_reader(fetch(&client, &mirror, "update.json")?.take(64 * 1024))
            .map_err(|e| e.to_string())?;
    let v = info["version"]
        .as_str()
        .and_then(version)
        .ok_or("Invalid release version")?;
    let os = if cfg!(windows) {
        "win32"
    } else if cfg!(target_os = "macos") {
        "darwin"
    } else {
        "linux"
    };
    let minimum = info["shell"]["required"][os]
        .as_str()
        .or_else(|| info["min_shell"].as_str())
        .and_then(version)
        .ok_or("Invalid shell requirement")?;
    let required = &minimum > shell(app);
    let recommended = info["shell"]["recommended"][os]
        .as_str()
        .and_then(version)
        .is_some_and(|v| &v > shell(app));
    let native = if let Some(key) = KEY.filter(|k| !k.trim().is_empty()) {
        // Keep shell updates on the official signed feed, independent of the code mirror.
        let endpoint = native_feed(&client, shell(app));
        let updater = app
            .updater_builder()
            .pubkey(key)
            .endpoints(vec![endpoint])
            .and_then(|b| b.timeout(Duration::from_secs(30)).build())
            .map_err(|e| e.to_string())?;
        match tauri::async_runtime::block_on(updater.check()) {
            Ok(update) => update,
            Err(e) => {
                note(app, "warn", format!("Native update feed: {e}"));
                None
            }
        }
    } else {
        None
    };
    let hint = native
        .as_ref()
        .map(|n| json!({"version":n.version,"kind":"shell","required":required}))
        .or_else(|| {
            (required || recommended)
                .then(|| json!({"version":v.to_string(),"kind":"manual","required":required}))
        });
    *u.native.lock().unwrap() = native;
    let current = u
        .running
        .lock()
        .unwrap()
        .clone()
        .unwrap_or_else(|| shell(app).clone());
    let pending = staged(&p).filter(|(v, _)| v > &current);
    let available =
        !required && v > current && pending.as_ref().is_none_or(|(installed, _)| &v > installed);
    if available {
        *u.offer.lock().unwrap() = Some(info);
    }
    let summary = if let Some((ready, _)) = &pending {
        format!("Code {ready} is already installed; restart to apply")
    } else if available {
        format!(
            "Code {v} is available (running code {current}, shell {})",
            shell(app)
        )
    } else if required {
        format!(
            "Release {v} requires desktop shell {minimum}; current shell is {}",
            shell(app)
        )
    } else {
        format!("Code is up to date: latest release is {v}, running code {current}")
    };
    note(app, "info", summary);
    if let Some(h) = &hint {
        let how = if h["kind"] == "shell" {
            "can be updated in place"
        } else {
            "needs the desktop installer"
        };
        note(
            app,
            "info",
            format!(
                "Desktop shell {} {how} (current {})",
                h["version"].as_str().unwrap_or("?"),
                shell(app)
            ),
        );
    }
    set(
        app,
        json!({"checkedAt":now(),"shellUpdate":hint,"phase":if pending.is_some() {"ready"} else if available || hint.is_some() {"available"} else {"latest"},
        "kind":if pending.is_some() || available {Some("app")} else {None},"version":pending.map(|(v,_)|v.to_string()).or_else(||available.then(||v.to_string()))}),
    );
    Ok(())
}

fn extract(file: fs::File, dir: &Path) -> Result<(), String> {
    let mut archive = zip::ZipArchive::new(file).map_err(|e| e.to_string())?;
    let mut size = 0_u64;
    for i in 0..archive.len() {
        let mut entry = archive.by_index(i).map_err(|e| e.to_string())?;
        let name = entry.enclosed_name().ok_or("Invalid ZIP path")?;
        if !name.starts_with("ga_harness")
            || entry.is_symlink()
            || name.components().any(|x| match x {
                Component::Normal(x) => {
                    let x = x.to_string_lossy();
                    x.contains(':') || x.contains('\\') || x.ends_with('.') || x.ends_with(' ')
                }
                _ => true,
            })
        {
            return Err("Unexpected ZIP entry".into());
        }
        size = size
            .checked_add(entry.size())
            .filter(|n| *n <= 4 * LIMIT)
            .ok_or("Expanded ZIP is too large")?;
        let dest = dir.join(name);
        if entry.is_dir() {
            fs::create_dir_all(&dest).map_err(|e| e.to_string())?;
            continue;
        }
        fs::create_dir_all(dest.parent().ok_or("Invalid ZIP parent")?)
            .map_err(|e| e.to_string())?;
        let mut out = fs::File::create_new(&dest).map_err(|e| e.to_string())?;
        let expected = entry.size();
        if io::copy(&mut (&mut entry).take(expected + 1), &mut out).map_err(|e| e.to_string())?
            != expected
        {
            return Err("Invalid ZIP entry size".into());
        }
    }
    if !dir.join("ga_harness/cli.py").is_file()
        || !dir
            .join("ga_harness/plugins/ui-web/dist/index.html")
            .is_file()
    {
        return Err("Update is missing required files".into());
    }
    Ok(())
}

fn install(app: &AppHandle) -> Result<(), String> {
    use std::io::{Seek, Write};
    let p = app.state::<Paths>();
    let u = app.state::<Updates>();
    let info = u
        .offer
        .lock()
        .unwrap()
        .clone()
        .ok_or("Check for a code update first")?;
    let v = info["version"]
        .as_str()
        .and_then(version)
        .ok_or("Invalid version")?;
    let entry = &info["app"];
    let size = entry["size"]
        .as_u64()
        .filter(|n| *n > 0 && *n <= LIMIT)
        .ok_or("Invalid update size")?;
    let sha = entry["sha256"]
        .as_str()
        .filter(|s| s.len() == 64)
        .ok_or("Missing SHA-256")?;
    let mirror = p.settings.lock().unwrap().mirror.clone();
    set(
        app,
        json!({"phase":"downloading","kind":"app","version":v.to_string(),"received":0,"total":size,"cancellable":true}),
    );
    note(
        app,
        "info",
        format!("Downloading code {v} ({:.1} MB)", size as f64 / 1048576.0),
    );
    let client = client()?;
    // The mirror is a transport only: trust metadata from GitHub, not the mirror.
    let official: Value =
        serde_json::from_reader(fetch(&client, "", "update.json")?.take(64 * 1024))
            .map_err(|e| e.to_string())?;
    if official != info {
        return Err("Mirror metadata differs from the official release".into());
    }
    let mut res = fetch(
        &client,
        &mirror,
        entry["file"].as_str().ok_or("Missing update file")?,
    )?;
    let mut file = tempfile::tempfile().map_err(|e| e.to_string())?;
    let mut hash = Sha256::new();
    let mut received = 0_u64;
    let mut last = 0;
    let mut buf = [0; 64 * 1024];
    loop {
        if u.cancel.load(Ordering::Acquire) {
            note(app, "warn", "Download cancelled");
            return Ok(());
        }
        let n = res.read(&mut buf).map_err(|e| e.to_string())?;
        if n == 0 {
            break;
        }
        received += n as u64;
        if received > size {
            return Err("Download exceeds declared size".into());
        }
        file.write_all(&buf[..n]).map_err(|e| e.to_string())?;
        hash.update(&buf[..n]);
        if received - last >= 512 * 1024 {
            last = received;
            set(app, json!({"received":received}));
        }
    }
    set(
        app,
        json!({"phase":"verifying","received":received,"cancellable":false}),
    );
    if received != size
        || hash
            .finalize()
            .iter()
            .map(|b| format!("{b:02x}"))
            .collect::<String>()
            != sha.to_ascii_lowercase()
    {
        return Err("Update SHA-256 or size mismatch".into());
    }
    if u.cancel.load(Ordering::Acquire) {
        return Ok(());
    }
    let root = root(&p);
    fs::create_dir_all(&root).map_err(|e| e.to_string())?;
    let tmp = tempfile::tempdir_in(&root).map_err(|e| e.to_string())?;
    file.rewind().map_err(|e| e.to_string())?;
    set(app, json!({"phase":"installing"}));
    extract(file, tmp.path())?;
    let dest = root.join(v.to_string());
    if dest.exists() {
        fs::remove_dir_all(&dest).map_err(|e| e.to_string())?;
    }
    fs::rename(tmp.path(), dest).map_err(|e| e.to_string())?;
    let mut marker = tempfile::NamedTempFile::new_in(&root).map_err(|e| e.to_string())?;
    write!(marker, "{v}").map_err(|e| e.to_string())?;
    marker
        .persist(root.join("next"))
        .map_err(|e| e.to_string())?;
    *u.offer.lock().unwrap() = None;
    note(
        app,
        "info",
        format!("Code {v} verified and installed; restart to apply"),
    );
    set(app, json!({"phase":"ready"}));
    Ok(())
}

fn install_shell(app: &AppHandle) -> Result<(), String> {
    use tauri_plugin_opener::OpenerExt;
    let u = app.state::<Updates>();
    let update = u.native.lock().unwrap().clone();
    let Some(update) = update else {
        note(
            app,
            "info",
            "Opening the release page to download the desktop installer",
        );
        return app
            .opener()
            .open_url(RELEASE, None::<&str>)
            .map_err(|e| e.to_string());
    };
    set(
        app,
        json!({"phase":"downloading","kind":"shell","version":update.version,"received":0,"total":0}),
    );
    let mut received = 0_u64;
    let bytes = tauri::async_runtime::block_on(update.download(
        |n, total| {
            received += n as u64;
            set(app, json!({"received":received,"total":total.unwrap_or(0)}));
        },
        || set(app, json!({"phase":"verifying"})),
    ))
    .map_err(|e| e.to_string())?;
    if bridge::running(app)? {
        return Err("Wait for running tasks to finish before installing the shell".into());
    }
    note(
        app,
        "info",
        format!(
            "Desktop shell {} downloaded and verified; installing",
            update.version
        ),
    );
    set(app, json!({"phase":"installing"}));
    crate::install_shell(app, update, bytes)
}

pub fn dispatch(app: &AppHandle, action: &str, payload: Value) -> Result<Value, String> {
    let u = app.state::<Updates>();
    match action {
        "update:state" => return Ok(snapshot(app)),
        "update:cancel" => {
            if snapshot(app)["cancellable"] == true {
                u.cancel.store(true, Ordering::Release);
            }
            return Ok(snapshot(app));
        }
        "update:restart" => return bridge::restart(app, false),
        "update:configure" => {
            let p = app.state::<Paths>();
            let mirror = payload["mirror"].as_str();
            if let Some(m) = mirror {
                asset(m, "update.json")?;
            }
            p.save(|s| {
                if let Some(m) = mirror {
                    s.mirror = m.into();
                }
                if let Some(a) = payload["autoCheck"].as_bool() {
                    s.auto_check = Some(a);
                }
            })?;
            set(app, json!({}));
            return Ok(snapshot(app));
        }
        "update:check" | "update:install" | "update:installShell" => {}
        _ => return Err("Unknown update action".into()),
    }
    let _busy = u
        .busy
        .try_lock()
        .map_err(|_| "An update operation is already running")?;
    u.cancel.store(false, Ordering::Release);
    set(app, json!({"busy":true,"error":null}));
    let result = match action {
        "update:check" => check(app),
        "update:install" => install(app),
        _ => install_shell(app),
    };
    let mut patch = json!({"busy":false,"cancellable":false});
    if let Err(e) = &result {
        note(app, "error", e.clone());
        patch["phase"] = json!("error");
        patch["error"] = json!(e);
    } else if u.cancel.load(Ordering::Acquire) {
        patch["phase"] = json!("available");
    }
    set(app, patch);
    result.map(|_| snapshot(app))
}

pub fn background(app: AppHandle) {
    std::thread::spawn(move || {
        std::thread::sleep(Duration::from_secs(15));
        loop {
            let paths = app.state::<Paths>();
            if paths.packaged()
                && paths.settings.lock().unwrap().auto_check.unwrap_or(true)
                && app
                    .state::<std::sync::Arc<crate::Runtime>>()
                    .backend_url
                    .lock()
                    .unwrap()
                    .is_some()
            {
                let _ = dispatch(&app, "update:check", Value::Null);
            }
            std::thread::sleep(Duration::from_secs(6 * 60 * 60));
        }
    });
}
