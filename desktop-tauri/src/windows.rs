use crate::{bridge, install::Paths, Runtime};
use serde_json::{json, Value};
use std::{
    collections::BTreeMap,
    fs,
    sync::{
        atomic::{AtomicBool, Ordering},
        Arc, Mutex,
    },
};
use tauri::{
    AppHandle, LogicalSize, Manager, PhysicalPosition, UserAttentionType, WebviewUrl,
    WebviewWindow, WebviewWindowBuilder,
};
use tauri_plugin_notification::NotificationExt;

#[derive(Clone, PartialEq)]
struct Spec {
    name: String,
    id: String,
    path: String,
    title: String,
    anchor: String,
    tray: String,
    overlay: bool,
    focusable: bool,
    width: f64,
    height: f64,
    data: Value,
}
impl Spec {
    fn label(&self) -> String {
        format!("gah-plugin-{}:{}", self.name, self.id)
    }
    fn requires_reopen(&self, other: &Self) -> bool {
        self.path != other.path
            || self.overlay != other.overlay
            || self.focusable != other.focusable
    }
}

#[derive(Clone, Copy)]
struct Drag {
    sx: f64,
    sy: f64,
    start: PhysicalPosition<i32>,
}
#[derive(Clone)]
struct Entry {
    spec: Spec,
    width: f64,
    height: f64,
    visible: bool,
    drag: Option<Drag>,
}
#[derive(Default)]
pub struct Windows {
    lifecycle: Mutex<()>,
    entries: Mutex<BTreeMap<String, Entry>>,
    position_write: Mutex<()>,
    main_web_focused: AtomicBool,
}

fn valid_id(s: &str) -> bool {
    !s.is_empty()
        && s.len() <= 64
        && s.as_bytes()[0].is_ascii_alphanumeric()
        && s.bytes()
            .all(|c| c.is_ascii_lowercase() || c.is_ascii_digit() || matches!(c, b'-' | b'_'))
}
fn text(value: &Value, fallback: &str, limit: usize) -> String {
    value
        .as_str()
        .filter(|s| !s.is_empty())
        .unwrap_or(fallback)
        .chars()
        .take(limit)
        .collect()
}
fn size(value: &Value, fallback: f64, min: f64, max: f64) -> f64 {
    value
        .as_f64()
        .filter(|v| v.is_finite())
        .map_or(fallback, |v| v.round().clamp(min, max))
}
fn sanitize(name: &str, raw: &Value) -> Option<Spec> {
    let id = raw["id"].as_str()?;
    if !valid_id(name) || !valid_id(id) {
        return None;
    }
    let path = raw["url"].as_str()?;
    let page = path.split('?').next()?;
    let suffix = page.strip_prefix(&format!("/web/{name}/"))?;
    if path.len() > 2048
        || path.contains('#')
        || !suffix.ends_with(".html")
        || suffix
            .split('/')
            .any(|s| s.is_empty() || s == "." || s == "..")
        || !suffix
            .bytes()
            .all(|c| c.is_ascii_alphanumeric() || matches!(c, b'-' | b'_' | b'.' | b'/'))
    {
        return None;
    }
    let overlay = match raw["kind"].as_str() {
        Some("window") => false,
        Some("overlay") if cfg!(any(windows, target_os = "macos")) => true,
        _ => return None,
    };
    let anchor = raw["anchor"]
        .as_str()
        .filter(|s| {
            matches!(
                *s,
                "top"
                    | "top-left"
                    | "top-right"
                    | "bottom"
                    | "bottom-left"
                    | "bottom-right"
                    | "center"
            )
        })
        .unwrap_or("top");
    let data = raw["data"].clone();
    if data.to_string().len() > 64 * 1024 {
        return None;
    }
    Some(Spec {
        name: name.into(),
        id: id.into(),
        path: path.into(),
        overlay,
        anchor: anchor.into(),
        title: text(&raw["title"], name, 80),
        tray: text(&raw["tray"], "", 40),
        focusable: raw["focusable"].as_bool().unwrap_or(!overlay),
        width: size(
            &raw["width"],
            if overlay { 240.0 } else { 480.0 },
            40.0,
            1600.0,
        ),
        height: size(
            &raw["height"],
            if overlay { 48.0 } else { 640.0 },
            24.0,
            1200.0,
        ),
        data,
    })
}
fn backend_url(app: &AppHandle) -> Result<tauri::Url, String> {
    let state = app.state::<Arc<Runtime>>();
    let url = state.backend_url.lock().unwrap().clone();
    url.ok_or_else(|| "Backend is unavailable".into())
}
fn create(app: &AppHandle, spec: &Spec) -> Result<WebviewWindow, String> {
    let url = backend_url(app)?
        .join(&spec.path)
        .map_err(|e| e.to_string())?;
    let allowed = url.clone();
    let mut builder = WebviewWindowBuilder::new(app, spec.label(), WebviewUrl::External(url))
        .title(&spec.title)
        .inner_size(spec.width, spec.height)
        .visible(false)
        .focused(false)
        .focusable(spec.focusable)
        .initialization_script(bridge::script(false))
        .disable_drag_drop_handler()
        .on_navigation(move |url| *url == allowed)
        .on_new_window(|_, _| tauri::webview::NewWindowResponse::Deny);
    if spec.overlay {
        builder = builder
            .decorations(false)
            .transparent(true)
            .shadow(false)
            .always_on_top(true)
            .skip_taskbar(true)
            .resizable(false)
            .minimizable(false)
            .maximizable(false);
        #[cfg(target_os = "macos")]
        {
            builder = builder.visible_on_all_workspaces(true);
        }
    }
    builder.build().map_err(|e| e.to_string())
}
fn sync(app: &AppHandle, payload: &Value) -> Result<Value, String> {
    let state = app.state::<Windows>();
    let _serial = state.lifecycle.lock().unwrap();
    backend_url(app)?;
    let mut next = BTreeMap::new();
    if let Some(plugins) = payload.as_array() {
        for plugin in plugins.iter().take(128) {
            let Some(name) = plugin["name"].as_str() else {
                continue;
            };
            let Some(windows) = plugin["desktop"].as_array() else {
                continue;
            };
            for raw in windows.iter().take(8) {
                if let Some(spec) = sanitize(name, raw) {
                    next.entry(format!("{}:{}", spec.name, spec.id))
                        .or_insert(spec);
                }
            }
        }
    }
    let (removed, current) = {
        let mut entries = state.entries.lock().unwrap();
        let mut old = std::mem::take(&mut *entries);
        let mut removed = Vec::new();
        for (key, spec) in next {
            let entry = match old.remove(&key) {
                Some(mut entry) if !entry.spec.requires_reopen(&spec) => {
                    entry.spec = spec;
                    entry
                }
                prior => {
                    if let Some(prior) = prior {
                        removed.push(prior.spec.label());
                    }
                    Entry {
                        width: spec.width,
                        height: spec.height,
                        spec,
                        visible: false,
                        drag: None,
                    }
                }
            };
            entries.insert(key, entry);
        }
        removed.extend(old.values().map(|entry| entry.spec.label()));
        let current = entries.values().cloned().collect::<Vec<_>>();
        (removed, current)
    };
    for label in removed {
        if let Some(window) = app.get_webview_window(&label) {
            let _ = window.destroy();
        }
    }
    let mut error = None;
    for entry in current {
        if let Some(window) = app.get_webview_window(&entry.spec.label()) {
            let _ = window.set_title(&entry.spec.title);
        } else if entry.spec.overlay {
            if let Err(e) = create(app, &entry.spec) {
                error.get_or_insert(e);
            }
        }
    }
    crate::refresh_tray(app)?;
    emit_all(app);
    if let Some(e) = error {
        return Err(e);
    }
    Ok(Value::Null)
}

pub fn tray_entries(app: &AppHandle) -> Vec<(String, String)> {
    app.state::<Windows>()
        .entries
        .lock()
        .unwrap()
        .iter()
        .filter(|(_, e)| !e.spec.tray.is_empty())
        .map(|(key, e)| (key.clone(), e.spec.tray.clone()))
        .collect()
}

pub fn close_all(app: &AppHandle) {
    let state = app.state::<Windows>();
    let _serial = state.lifecycle.lock().unwrap();
    let old = std::mem::take(&mut *state.entries.lock().unwrap());
    for entry in old.values() {
        if let Some(window) = app.get_webview_window(&entry.spec.label()) {
            let _ = window.destroy();
        }
    }
    let _ = crate::refresh_tray(app);
}

pub fn open(app: &AppHandle, key: &str) -> Result<Value, String> {
    let state = app.state::<Windows>();
    let _serial = state.lifecycle.lock().unwrap();
    let spec = state
        .entries
        .lock()
        .unwrap()
        .get(key)
        .map(|e| e.spec.clone())
        .ok_or("Unknown plugin window")?;
    let window = match app.get_webview_window(&spec.label()) {
        Some(w) => w,
        None => create(app, &spec)?,
    };
    if !spec.overlay {
        window
            .unminimize()
            .and_then(|_| window.show())
            .map_err(|e| e.to_string())?;
        if spec.focusable {
            window.set_focus().map_err(|e| e.to_string())?;
        }
    }
    Ok(json!(true))
}

fn entry(window: &WebviewWindow) -> Option<Entry> {
    let key = window.label().strip_prefix("gah-plugin-")?;
    window
        .app_handle()
        .state::<Windows>()
        .entries
        .lock()
        .unwrap()
        .get(key)
        .cloned()
}

#[cfg(windows)]
fn hwnd_is_foreground(window: &WebviewWindow) -> bool {
    use std::ffi::c_void;
    #[link(name = "user32")]
    extern "system" {
        fn GetForegroundWindow() -> *mut c_void;
    }
    window
        .hwnd()
        .ok()
        .is_some_and(|hwnd| unsafe { GetForegroundWindow() } as usize == hwnd.0 as usize)
}

fn main_is_focused(app: &AppHandle) -> bool {
    let Some(window) = app.get_webview_window("main") else {
        return false;
    };
    if !window.is_visible().unwrap_or(false) || window.is_minimized().unwrap_or(false) {
        return false;
    }
    // On Windows, WebView2 is a child HWND that takes keyboard focus from the host frame, so
    // tao's WM_KILLFOCUS leaves window.is_focused() false even while the user works in main.
    #[cfg(windows)]
    {
        hwnd_is_foreground(&window)
    }
    #[cfg(not(windows))]
    {
        window.is_focused().unwrap_or(false)
            || app
                .state::<Windows>()
                .main_web_focused
                .load(Ordering::Acquire)
    }
}

pub fn set_main_web_focused(app: &AppHandle, focused: bool) {
    app.state::<Windows>()
        .main_web_focused
        .store(focused, Ordering::Release);
    if focused {
        if let Some(main) = app.get_webview_window("main") {
            let _ = main.request_user_attention(None);
        }
    }
    emit_all(app);
}

fn emit_state(window: &WebviewWindow, entry: &Entry) {
    let app = window.app_handle();
    let focused = main_is_focused(app);
    let spec = &entry.spec;
    bridge::emit(
        window,
        "plugin:state",
        &json!({"mainFocused": focused, "plugin": spec.name,
        "window": spec.id, "kind": if spec.overlay {"overlay"} else {"window"}, "data": spec.data}),
    );
}

pub fn emit_all(app: &AppHandle) {
    let entries: Vec<_> = app
        .state::<Windows>()
        .entries
        .lock()
        .unwrap()
        .values()
        .cloned()
        .collect();
    for entry in entries {
        if let Some(window) = app.get_webview_window(&entry.spec.label()) {
            emit_state(&window, &entry);
        }
    }
}

fn position_file(app: &AppHandle) -> std::path::PathBuf {
    app.state::<Paths>().home().join("plugin-windows.json")
}
fn positions(app: &AppHandle) -> BTreeMap<String, (i32, i32)> {
    fs::read(position_file(app))
        .ok()
        .and_then(|v| serde_json::from_slice(&v).ok())
        .unwrap_or_default()
}
fn save_position(app: &AppHandle, key: &str, point: (i32, i32)) -> Result<(), String> {
    use std::io::Write;
    let state = app.state::<Windows>();
    let _write = state.position_write.lock().unwrap();
    let file = position_file(app);
    let mut points = positions(app);
    points.insert(key.into(), point);
    let mut pending =
        tempfile::NamedTempFile::new_in(file.parent().ok_or("Missing app directory")?)
            .map_err(|e| e.to_string())?;
    pending
        .write_all(&serde_json::to_vec(&points).map_err(|e| e.to_string())?)
        .map_err(|e| e.to_string())?;
    pending.persist(file).map_err(|e| e.to_string())?;
    Ok(())
}
fn apply_layout(window: &WebviewWindow, entry: &Entry, key: &str) -> Result<(), String> {
    let result = (|| -> tauri::Result<()> {
        if !entry.spec.overlay {
            return window.set_size(LogicalSize::new(entry.width, entry.height));
        }
        if !entry.visible {
            return window.hide();
        }
        if entry.drag.is_some() {
            return Ok(());
        }
        let saved = positions(window.app_handle()).get(key).copied();
        let target = match saved {
            Some((x, y)) => window
                .monitor_from_point(f64::from(x), f64::from(y))?
                .or(window.primary_monitor()?),
            None => window.primary_monitor()?,
        };
        if let Some(monitor) = target {
            let area = monitor.work_area();
            let scale = monitor.scale_factor();
            let left = f64::from(area.position.x);
            let top = f64::from(area.position.y);
            let right = left + f64::from(area.size.width);
            let bottom = top + f64::from(area.size.height);
            let width = entry.width * scale;
            let height = entry.height * scale;
            let ax = if entry.spec.anchor.ends_with("left") {
                0.0
            } else if entry.spec.anchor.ends_with("right") {
                1.0
            } else {
                0.5
            };
            let ay = if entry.spec.anchor.starts_with("top") {
                0.0
            } else if entry.spec.anchor.starts_with("bottom") {
                1.0
            } else {
                0.5
            };
            let default = (
                left + 4.0 * scale + (right - left - 8.0 * scale) * ax,
                top + 4.0 * scale + (bottom - top - 8.0 * scale) * ay,
            );
            let (x, y) = saved
                .map(|(x, y)| (f64::from(x), f64::from(y)))
                .unwrap_or(default);
            let x = (x - width * ax).clamp(left, (right - width).max(left));
            let y = (y - height * ay).clamp(top, (bottom - height).max(top));
            window.set_position(PhysicalPosition::new(x.round() as i32, y.round() as i32))?;
        }
        window.set_size(LogicalSize::new(entry.width, entry.height))?;
        window.show()
    })();
    result.map_err(|e| e.to_string())
}

fn layout(window: &WebviewWindow, key: &str, payload: &Value) -> Result<(), String> {
    let state = window.app_handle().state::<Windows>();
    let entry = {
        let mut entries = state.entries.lock().unwrap();
        let e = entries.get_mut(key).ok_or("Unknown plugin window")?;
        e.width = size(&payload["width"], e.width, 40.0, 1600.0);
        e.height = size(&payload["height"], e.height, 24.0, 1200.0);
        e.visible = payload["visible"].as_bool().unwrap_or(true);
        e.clone()
    };
    apply_layout(window, &entry, key)
}
fn drag(window: &WebviewWindow, key: &str, payload: &Value) -> Result<(), String> {
    let app = window.app_handle();
    let state = app.state::<Windows>();
    let entry = entry(window)
        .filter(|entry| entry.spec.overlay)
        .ok_or("Overlay required")?;
    let x = payload["x"]
        .as_f64()
        .unwrap_or(0.0)
        .clamp(-100_000.0, 100_000.0);
    let y = payload["y"]
        .as_f64()
        .unwrap_or(0.0)
        .clamp(-100_000.0, 100_000.0);
    match payload["phase"].as_str() {
        Some("start") => {
            let start = window.outer_position().map_err(|e| e.to_string())?;
            if let Some(e) = state.entries.lock().unwrap().get_mut(key) {
                e.drag = Some(Drag {
                    sx: x,
                    sy: y,
                    start,
                });
            }
        }
        Some("move" | "end") => {
            if let Some(d) = entry.drag {
                let scale = window.scale_factor().map_err(|e| e.to_string())?;
                let point = PhysicalPosition::new(
                    d.start.x + ((x - d.sx) * scale).round() as i32,
                    d.start.y + ((y - d.sy) * scale).round() as i32,
                );
                window.set_position(point).map_err(|e| e.to_string())?;
                if payload["phase"] == "end" {
                    let current = {
                        let mut entries = state.entries.lock().unwrap();
                        entries.get_mut(key).map(|e| {
                            e.drag = None;
                            e.clone()
                        })
                    };
                    if let Some(current) = current {
                        let a = &current.spec.anchor;
                        let px = if a.ends_with("left") {
                            0.0
                        } else if a.ends_with("right") {
                            1.0
                        } else {
                            0.5
                        };
                        let py = if a.starts_with("top") {
                            0.0
                        } else if a.starts_with("bottom") {
                            1.0
                        } else {
                            0.5
                        };
                        if point != d.start {
                            save_position(
                                app,
                                key,
                                (
                                    point.x + (px * current.width * scale).round() as i32,
                                    point.y + (py * current.height * scale).round() as i32,
                                ),
                            )?;
                        }
                        apply_layout(window, &current, key)?;
                    }
                }
            }
        }
        _ => return Err("Invalid drag phase".into()),
    }
    Ok(())
}

pub fn dispatch(window: &WebviewWindow, action: &str, payload: Value) -> Result<Value, String> {
    let app = window.app_handle();
    let main = window.label() == "main";
    let plugin = entry(window);
    if !main && plugin.is_none() {
        return Err("Unknown plugin window".into());
    }
    match action {
        "plugin:sync" if main => return sync(app, &payload),
        "plugin:open" if main => {
            return open(app, payload.as_str().ok_or("Expected a window key")?)
        }
        "plugin:notify" => {
            app.notification()
                .builder()
                .title(text(&payload["title"], "GenericAgent-Harness", 120))
                .body(text(&payload["body"], "", 400))
                .show()
                .map_err(|e| e.to_string())?;
        }
        "plugin:flash" => {
            if let Some(main) = app.get_webview_window("main") {
                let on = payload.as_bool().unwrap_or(true) && !main_is_focused(app);
                main.request_user_attention(on.then_some(UserAttentionType::Informational))
                    .map_err(|e| e.to_string())?;
            }
        }
        _ => {
            let plugin = plugin.ok_or("Plugin window required")?;
            let key = window
                .label()
                .strip_prefix("gah-plugin-")
                .ok_or("Invalid plugin window")?;
            match action {
                "plugin:state" => emit_state(window, &plugin),
                "plugin:openMain" => crate::show_main(app),
                "plugin:layout" => layout(window, key, &payload)?,
                "plugin:drag" => drag(window, key, &payload)?,
                _ => return Err("Unknown plugin action".into()),
            }
        }
    }
    Ok(Value::Null)
}
