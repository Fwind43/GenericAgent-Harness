use crate::{bridge, install::Paths};
use semver::Version;
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{
    cell::RefCell,
    fs,
    future::Future,
    io::{self, Read, Seek, SeekFrom, Write},
    path::{Component, Path, PathBuf},
    sync::{
        atomic::{AtomicU8, Ordering},
        mpsc, Arc, Mutex,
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
    op: Mutex<Option<Arc<Op>>>,
    /// Serialises writes to the resumable `.part` download between an abandoned worker and the
    /// next attempt.
    part: Mutex<()>,
    running: Mutex<Option<Version>>,
    log: Mutex<Vec<Value>>,
}

const LOG_MAX: usize = 200;

const RUNNING: u8 = 0;
const CANCELLED: u8 = 1;
const COMMITTED: u8 = 2;

/// One check or download run. Cancelling abandons its worker thread right away (it may still be
/// blocked on a slow mirror); anything a cancelled worker would publish afterwards is dropped.
/// Once the run commits (verification/installation started) it can no longer be cancelled.
#[derive(Default)]
struct Op(AtomicU8);

impl Op {
    fn cancel(&self) -> bool {
        self.0
            .compare_exchange(RUNNING, CANCELLED, Ordering::AcqRel, Ordering::Acquire)
            .is_ok()
    }
    fn commit(&self) -> bool {
        match self
            .0
            .compare_exchange(RUNNING, COMMITTED, Ordering::AcqRel, Ordering::Acquire)
        {
            Ok(_) => true,
            Err(state) => state == COMMITTED,
        }
    }
    fn cancelled(&self) -> bool {
        self.0.load(Ordering::Acquire) == CANCELLED
    }
}

thread_local! {
    static OP: RefCell<Option<Arc<Op>>> = const { RefCell::new(None) };
}
fn current() -> Option<Arc<Op>> {
    OP.with(|o| o.borrow().clone())
}
/// True on a worker thread whose run was cancelled.
fn stale() -> bool {
    current().is_some_and(|op| op.cancelled())
}
/// Make the current run non-cancellable; false if it was cancelled first.
fn commit() -> bool {
    current().is_none_or(|op| op.commit())
}

/// Run a future on the async runtime, aborting it when the current run is cancelled.
fn wait_async<T: Send + 'static>(fut: impl Future<Output = T> + Send + 'static) -> Option<T> {
    let op = current();
    let (tx, rx) = mpsc::channel();
    let task = tauri::async_runtime::spawn(async move {
        let _ = tx.send(fut.await);
    });
    loop {
        match rx.recv_timeout(Duration::from_millis(100)) {
            Ok(v) => return Some(v),
            Err(mpsc::RecvTimeoutError::Timeout) => {
                if op.as_ref().is_some_and(|op| op.cancelled()) {
                    task.abort();
                    return None;
                }
            }
            Err(mpsc::RecvTimeoutError::Disconnected) => return None,
        }
    }
}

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
    if stale() {
        return;
    }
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
    if stale() {
        return;
    }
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
/// Fetch `file` starting at byte `offset`. Returns whether the response resumes at `offset`;
/// mirrors that ignore or reject the range get a full download instead.
fn fetch_from(
    client: &reqwest::blocking::Client,
    mirror: &str,
    file: &str,
    offset: u64,
) -> Result<(reqwest::blocking::Response, bool), String> {
    use reqwest::{header, StatusCode};
    if offset > 0 {
        let res = client
            .get(asset(mirror, file)?)
            .header(header::RANGE, format!("bytes={offset}-"))
            .send()
            .map_err(|e| e.without_url().to_string())?;
        if res.status() == StatusCode::OK {
            return Ok((res, false));
        }
        let resumed = res.status() == StatusCode::PARTIAL_CONTENT
            && res
                .headers()
                .get(header::CONTENT_RANGE)
                .and_then(|v| v.to_str().ok())
                .is_some_and(|v| v.starts_with(&format!("bytes {offset}-")));
        if resumed {
            return Ok((res, true));
        }
        if stale() {
            return Err("cancelled".into());
        }
    }
    fetch(client, mirror, file).map(|r| (r, false))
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
        json!({"phase":"checking","kind":null,"error":null,"version":null,"shellUpdate":null,"received":0,"total":0,"cancellable":true}),
    );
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
        match wait_async(async move { updater.check().await }) {
            Some(Ok(update)) => update,
            Some(Err(e)) => {
                note(app, "warn", format!("Native update feed: {e}"));
                None
            }
            None => return Ok(()),
        }
    } else {
        None
    };
    if stale() {
        return Ok(());
    }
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
    *u.offer.lock().unwrap() = available.then_some(info);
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
    let mut view = checked_view(pending.map(|(v, _)| v), available, &v, hint);
    view["checkedAt"] = json!(now());
    set(app, view);
    Ok(())
}

/// State published after a completed check. `phase`/`kind`/`version` describe the code update
/// only; a desktop shell update travels separately in `shellUpdate`.
fn checked_view(
    pending: Option<Version>,
    available: bool,
    latest: &Version,
    hint: Option<Value>,
) -> Value {
    json!({"shellUpdate":hint,"phase":if pending.is_some() {"ready"} else if available {"available"} else {"latest"},
    "kind":if pending.is_some() || available {Some("app")} else {None},"version":pending.map(|v|v.to_string()).or_else(||available.then(||latest.to_string()))})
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
    let sha = sha.to_ascii_lowercase();
    let mirror = p.settings.lock().unwrap().mirror.clone();
    let root = root(&p);
    let downloads = root.join("download");
    fs::create_dir_all(&downloads).map_err(|e| e.to_string())?;
    let part = downloads.join(format!("{sha}.part"));
    // Only one partial download is kept: drop leftovers from other releases.
    if let Ok(entries) = fs::read_dir(&downloads) {
        for e in entries.flatten() {
            if e.path() != part {
                let _ = fs::remove_file(e.path());
            }
        }
    }
    let mut file = {
        let _lock = u.part.lock().unwrap();
        fs::OpenOptions::new()
            .read(true)
            .write(true)
            .create(true)
            .truncate(false)
            .open(&part)
            .map_err(|e| e.to_string())?
    };
    let mut offset = file.metadata().map_err(|e| e.to_string())?.len();
    if offset > size {
        file.set_len(0).map_err(|e| e.to_string())?;
        offset = 0;
    }
    set(
        app,
        json!({"phase":"downloading","kind":"app","version":v.to_string(),"received":offset,"total":size,"cancellable":true}),
    );
    if offset > 0 {
        note(
            app,
            "info",
            format!(
                "Resuming code {v} at {:.1} of {:.1} MB",
                offset as f64 / 1048576.0,
                size as f64 / 1048576.0
            ),
        );
    } else {
        note(
            app,
            "info",
            format!("Downloading code {v} ({:.1} MB)", size as f64 / 1048576.0),
        );
    }
    let client = client()?;
    // The mirror is a transport only: trust metadata from GitHub, not the mirror.
    let official: Value =
        serde_json::from_reader(fetch(&client, "", "update.json")?.take(64 * 1024))
            .map_err(|e| e.to_string())?;
    if stale() {
        return Ok(());
    }
    if official != info {
        return Err("Mirror metadata differs from the official release".into());
    }
    let mut received = offset;
    if offset < size {
        let (mut res, resumed) = fetch_from(
            &client,
            &mirror,
            entry["file"].as_str().ok_or("Missing update file")?,
            offset,
        )?;
        if stale() {
            return Ok(());
        }
        if !resumed {
            received = 0;
            if offset > 0 {
                note(app, "info", "This source cannot resume; downloading from the start");
            }
        }
        {
            let _lock = u.part.lock().unwrap();
            if stale() {
                return Ok(());
            }
            file.set_len(received).map_err(|e| e.to_string())?;
            file.seek(SeekFrom::Start(received))
                .map_err(|e| e.to_string())?;
        }
        set(app, json!({"received":received}));
        let mut last = received;
        let mut buf = [0; 64 * 1024];
        loop {
            if stale() {
                return Ok(());
            }
            let n = res.read(&mut buf).map_err(|e| e.to_string())?;
            if n == 0 {
                break;
            }
            if received + n as u64 > size {
                drop(file);
                let _ = fs::remove_file(&part);
                return Err("Download exceeds declared size".into());
            }
            {
                // An abandoned (cancelled) worker must never touch the file again.
                let _lock = u.part.lock().unwrap();
                if stale() {
                    return Ok(());
                }
                file.write_all(&buf[..n]).map_err(|e| e.to_string())?;
            }
            received += n as u64;
            if received - last >= 512 * 1024 {
                last = received;
                set(app, json!({"received":received}));
            }
        }
    }
    if !commit() {
        return Ok(());
    }
    set(
        app,
        json!({"phase":"verifying","received":received,"cancellable":false}),
    );
    file.flush().map_err(|e| e.to_string())?;
    file.rewind().map_err(|e| e.to_string())?;
    let mut hash = Sha256::new();
    {
        let mut buf = [0; 64 * 1024];
        let mut reader = (&file).take(size + 1);
        loop {
            let n = reader.read(&mut buf).map_err(|e| e.to_string())?;
            if n == 0 {
                break;
            }
            hash.update(&buf[..n]);
        }
    }
    if received != size
        || hash
            .finalize()
            .iter()
            .map(|b| format!("{b:02x}"))
            .collect::<String>()
            != sha
    {
        drop(file);
        let _ = fs::remove_file(&part);
        return Err("Update SHA-256 or size mismatch".into());
    }
    let tmp = tempfile::tempdir_in(&root).map_err(|e| e.to_string())?;
    file.rewind().map_err(|e| e.to_string())?;
    set(app, json!({"phase":"installing"}));
    let extracted = extract(file, tmp.path());
    let _ = fs::remove_file(&part);
    extracted?;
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
        json!({"phase":"downloading","kind":"shell","version":update.version,"received":0,"total":0,"cancellable":true}),
    );
    let op = current();
    let (progress, verifying) = (app.clone(), app.clone());
    let (op_progress, op_verifying) = (op.clone(), op);
    let mut received = 0_u64;
    let pending = update.clone();
    let Some(bytes) = wait_async(async move {
        pending
            .download(
                move |n, total| {
                    if op_progress.as_ref().is_some_and(|o| o.cancelled()) {
                        return;
                    }
                    received += n as u64;
                    set(
                        &progress,
                        json!({"received":received,"total":total.unwrap_or(0)}),
                    );
                },
                move || {
                    if !op_verifying.as_ref().is_some_and(|o| o.cancelled()) {
                        set(&verifying, json!({"phase":"verifying"}));
                    }
                },
            )
            .await
    }) else {
        return Ok(());
    };
    let bytes = bytes.map_err(|e| e.to_string())?;
    if !commit() {
        return Ok(());
    }
    set(app, json!({"cancellable":false}));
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
            let op = u.op.lock().unwrap().clone();
            if op.is_some_and(|op| op.cancel()) {
                note(app, "warn", "Cancelled; you can switch the source and try again");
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
    // Restored when the run is cancelled, so cancelling leaves the previous result in place.
    let before = snapshot(app);
    let op = Arc::new(Op::default());
    *u.op.lock().unwrap() = Some(op.clone());
    set(app, json!({"busy":true,"error":null}));
    // The work runs on its own thread so a cancel takes effect at once, even while a slow
    // source is stuck in a read; the abandoned thread is muted and ends on its own.
    let (tx, rx) = mpsc::channel();
    let (worker_app, worker_op, worker_action) = (app.clone(), op.clone(), action.to_string());
    let spawned = std::thread::Builder::new()
        .name("gah-update".into())
        .spawn(move || {
            OP.with(|o| *o.borrow_mut() = Some(worker_op));
            let app = &worker_app;
            let result = match worker_action.as_str() {
                "update:check" => check(app),
                "update:install" => install(app),
                _ => install_shell(app),
            };
            let _ = tx.send(result);
        });
    let result = match spawned {
        Err(e) => Err(e.to_string()),
        Ok(_) => loop {
            match rx.recv_timeout(Duration::from_millis(100)) {
                Ok(r) => break r,
                Err(mpsc::RecvTimeoutError::Timeout) if op.cancelled() => break Ok(()),
                Err(mpsc::RecvTimeoutError::Timeout) => {}
                Err(mpsc::RecvTimeoutError::Disconnected) => {
                    break Err("Update operation stopped unexpectedly".into())
                }
            }
        },
    };
    *u.op.lock().unwrap() = None;
    let mut patch = json!({"busy":false,"cancellable":false});
    if op.cancelled() {
        for k in ["phase", "kind", "version", "shellUpdate", "received", "total", "error"] {
            patch[k] = before[k].clone();
        }
        if patch["phase"] == "checking" || patch["phase"] == "downloading" {
            patch["phase"] = json!("idle");
        }
        set(app, patch);
        return Ok(snapshot(app));
    }
    if let Err(e) = &result {
        note(app, "error", e.clone());
        patch["phase"] = json!("error");
        patch["error"] = json!(e);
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

#[cfg(test)]
mod tests {
    use super::*;

    fn ver(s: &str) -> Version {
        Version::parse(s).unwrap()
    }

    #[test]
    fn shell_hint_alone_keeps_code_latest() {
        // Issue #11: code up to date + recommended shell update must not become
        // phase=available with an empty kind/version ("代码 null 可更新").
        for hint in [
            json!({"version":"0.1.23","kind":"shell","required":false}),
            json!({"version":"0.1.23","kind":"manual","required":false}),
            json!({"version":"0.1.23","kind":"manual","required":true}),
        ] {
            let view = checked_view(None, false, &ver("0.1.23"), Some(hint.clone()));
            assert_eq!(view["phase"], "latest", "{view}");
            assert!(view["kind"].is_null() && view["version"].is_null(), "{view}");
            assert_eq!(view["shellUpdate"], hint);
        }
    }

    #[test]
    fn code_update_and_ready_states_are_unchanged() {
        let hint = json!({"version":"0.1.23","kind":"manual","required":false});
        let view = checked_view(None, true, &ver("0.1.23"), Some(hint.clone()));
        assert_eq!(view["phase"], "available");
        assert_eq!(view["kind"], "app");
        assert_eq!(view["version"], "0.1.23");
        assert_eq!(view["shellUpdate"], hint);

        let view = checked_view(Some(ver("0.1.22")), false, &ver("0.1.23"), None);
        assert_eq!(view["phase"], "ready");
        assert_eq!(view["kind"], "app");
        assert_eq!(view["version"], "0.1.22");

        let view = checked_view(None, false, &ver("0.1.23"), None);
        assert_eq!(view["phase"], "latest");
        assert!(view["kind"].is_null() && view["version"].is_null() && view["shellUpdate"].is_null());
    }
}
