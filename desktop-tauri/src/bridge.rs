use crate::{install::Paths, Runtime};
use serde_json::{json, Value};
use std::{
    path::{Path, PathBuf},
    sync::{
        atomic::{AtomicUsize, Ordering},
        Arc, Mutex,
    },
};
use tauri::{
    menu::{Menu, MenuItem, PredefinedMenuItem},
    AppHandle, Manager, WebviewWindow,
};
use tauri_plugin_autostart::ManagerExt as AutostartExt;
use tauri_plugin_dialog::DialogExt;
use tauri_plugin_opener::OpenerExt;

pub fn script(is_main: bool) -> String {
    let platform = if cfg!(windows) {
        "win32"
    } else if cfg!(target_os = "macos") {
        "darwin"
    } else {
        "linux"
    };
    include_str!("bridge.js")
        .replace("__GAH_PLATFORM__", platform)
        .replace("__GAH_MAIN__", if is_main { "true" } else { "false" })
}

fn folder(
    app: &AppHandle,
    title: Option<&str>,
    start: Option<&Path>,
) -> Result<Option<PathBuf>, String> {
    let mut picker = app.dialog().file();
    if let Some(title) = title {
        picker = picker.set_title(title);
    }
    if let Some(start) = start {
        picker = picker.set_directory(start);
    }
    picker
        .blocking_pick_folder()
        .map(|p| p.into_path().map_err(|e| e.to_string()))
        .transpose()
}

/// The file a page's context menu was opened for, with the window that asked for it.
static FILE_MENU: Mutex<Option<(String, PathBuf)>> = Mutex::new(None);

/// Show the native menu for a referenced local file (resolved by the backend).
fn file_menu(window: &WebviewWindow, english: bool, path: PathBuf) -> Result<Value, String> {
    let app = window.app_handle();
    let t = |zh: &'static str, en: &'static str| if english { en } else { zh };
    let item = |id: &str, text: &str| {
        MenuItem::with_id(app, id, text, true, None::<&str>).map_err(|e| e.to_string())
    };
    let reveal = item("file:reveal", t("在文件夹中显示", "Show in folder"))?;
    let open = item("file:open", t("用默认应用打开", "Open with default app"))?;
    let separator = PredefinedMenuItem::separator(app).map_err(|e| e.to_string())?;
    let copy = item("file:copy", t("复制文件路径", "Copy file path"))?;
    let menu =
        Menu::with_items(app, &[&reveal, &open, &separator, &copy]).map_err(|e| e.to_string())?;
    *FILE_MENU.lock().unwrap() = Some((window.label().to_string(), path));
    window.popup_menu(&menu).map_err(|e| e.to_string())?;
    Ok(Value::Null)
}

/// Global menu-event hook for the file menu's items.
pub fn on_menu_event(app: &AppHandle, id: &str) {
    if !id.starts_with("file:") {
        return;
    }
    let Some((label, path)) = FILE_MENU.lock().unwrap().take() else {
        return;
    };
    let result = match id {
        "file:reveal" => app
            .opener()
            .reveal_item_in_dir(&path)
            .map_err(|e| e.to_string()),
        "file:open" => app
            .opener()
            .open_path(path.to_string_lossy().into_owned(), None::<&str>)
            .map_err(|e| e.to_string()),
        "file:copy" => {
            if let Some(window) = app.get_webview_window(&label) {
                emit(&window, "file:copy", &json!(path.to_string_lossy()));
            }
            Ok(())
        }
        _ => Ok(()),
    };
    if let Err(error) = result {
        eprintln!("{id} failed for {}: {error}", path.display());
    }
}

pub fn emit(window: &WebviewWindow, channel: &str, data: &Value) {
    let app = window.app_handle();
    let state = app.state::<Arc<Runtime>>();
    let origin = state
        .backend_url
        .lock()
        .unwrap()
        .as_ref()
        .map(|url| url.origin().ascii_serialization());
    if let Some(origin) = origin {
        let args = json!([channel, data]);
        let origin = json!(origin);
        let _ = window.eval(format!("if(location.origin==={origin})window.dispatchEvent(new CustomEvent('gah-desktop',{{detail:{args}}}));"));
    }
}

pub fn running(app: &AppHandle) -> Result<bool, String> {
    let state = app.state::<Arc<Runtime>>();
    let url = state
        .backend_url
        .lock()
        .unwrap()
        .clone()
        .ok_or("Backend is not ready")?;
    let token = state
        .backend_token
        .lock()
        .unwrap()
        .clone()
        .ok_or("Backend is not ready")?;
    let response = reqwest::blocking::Client::builder()
        .no_proxy()
        .redirect(reqwest::redirect::Policy::none())
        .timeout(std::time::Duration::from_secs(3))
        .build()
        .map_err(|e| e.to_string())?
        .get(url.join("/api/state").map_err(|e| e.to_string())?)
        .header("X-GAH-Token", token)
        .send()
        .and_then(|r| r.error_for_status())
        .and_then(|r| r.json::<Value>())
        .map_err(|_| "Unable to confirm whether the backend is idle".to_string())?;
    response
        .get("running")
        .and_then(Value::as_bool)
        .ok_or("Invalid backend activity status".into())
}

#[tauri::command]
pub async fn desktop_call(
    window: WebviewWindow,
    action: String,
    payload: Value,
) -> Result<Value, String> {
    tauri::async_runtime::spawn_blocking(move || dispatch(window, &action, payload))
        .await
        .map_err(|e| e.to_string())?
}

fn dispatch(window: WebviewWindow, action: &str, payload: Value) -> Result<Value, String> {
    let app = window.app_handle();
    let state = app.state::<Arc<Runtime>>();
    let here = window.url().map_err(|e| e.to_string())?;
    if state.quitting.load(Ordering::Acquire)
        || !state
            .backend_url
            .lock()
            .unwrap()
            .as_ref()
            .is_some_and(|base| base.origin() == here.origin())
    {
        return Err("Desktop bridge is not available on this page".into());
    }
    let main = window.label() == "main";
    if !main && !action.starts_with("plugin:") {
        return Err("Main window required".into());
    }
    let paths = app.state::<Paths>();
    match action {
        "migration:ready" => {
            crate::migration::confirm_ready(app).map_err(|e| e.to_string())?;
            Ok(Value::Null)
        }
        "focus" => {
            crate::windows::set_main_web_focused(app, payload.as_bool().unwrap_or(false));
            Ok(Value::Null)
        }
        "fileMenu" => {
            let path = payload
                .as_str()
                .map(PathBuf::from)
                .filter(|p| p.is_absolute() && p.exists())
                .ok_or("An existing absolute path is required")?;
            let english = paths.settings.lock().unwrap().language == "en";
            file_menu(&window, english, path)
        }
        "directory" => Ok(json!(folder(
            app,
            payload["title"].as_str(),
            payload["defaultPath"].as_str().map(Path::new)
        )?)),
        "openPath" => {
            let path = payload
                .as_str()
                .map(Path::new)
                .filter(|p| p.is_absolute())
                .ok_or("An absolute path is required")?;
            app.opener()
                .open_path(path.to_string_lossy().into_owned(), None::<&str>)
                .map_err(|e| e.to_string())?;
            Ok(json!(true))
        }
        "openExternal" => {
            let url = tauri::Url::parse(payload.as_str().ok_or("A URL is required")?)
                .map_err(|e| e.to_string())?;
            if !matches!(url.scheme(), "https" | "http" | "mailto") {
                return Err("Unsupported URL scheme".into());
            }
            app.opener()
                .open_url(url.as_str(), None::<&str>)
                .map_err(|e| e.to_string())?;
            Ok(json!(true))
        }
        "openWindow" => {
            let url = tauri::Url::parse(payload.as_str().ok_or("A URL is required")?)
                .map_err(|e| e.to_string())?;
            if url.origin() != here.origin() {
                return Err("Only backend pages open in an app window".into());
            }
            open_page(app, url)?;
            Ok(json!(true))
        }
        "ga:info" => Ok(paths.info()),
        "ga:choose" => {
            if Paths::locked() {
                return Err("GAH_TAURI_GA_ROOT is set".into());
            }
            let start = paths.next().path;
            let Some(chosen) = folder(app, Some("GenericAgent (agentmain.py)"), start.as_deref())?
            else {
                return Ok(json!({"canceled": true, "info": paths.info()}));
            };
            match paths.choose(chosen) {
                Ok(()) => Ok(json!({"info": paths.info()})),
                Err(e) => Ok(json!({"error": e, "info": paths.info()})),
            }
        }
        "ga:set" => {
            if Paths::locked() {
                return Err("GAH_TAURI_GA_ROOT is set".into());
            }
            let bundled = match payload.as_str() {
                Some("auto") => false,
                Some("bundled") if paths.bundled_available() => true,
                _ => return Err("Unavailable GA directory mode".into()),
            };
            paths.save(|s| {
                s.custom = None;
                s.bundled = bundled;
            })?;
            Ok(json!({"info": paths.info()}))
        }
        "ga:restart" => restart(app, payload.as_bool().unwrap_or(false)),
        "language" => {
            let lang = if payload.as_str().is_some_and(|l| l.starts_with("en")) {
                "en"
            } else {
                "zh"
            };
            if paths.settings.lock().unwrap().language != lang {
                paths.save(|s| s.language = lang.into())?;
                crate::refresh_tray(app)?;
            }
            Ok(Value::Null)
        }
        "autostart:get" | "autostart:set" => {
            let manager = app.autolaunch();
            if action == "autostart:set" {
                if payload.as_bool().ok_or("Expected a boolean")? {
                    manager.enable()
                } else {
                    manager.disable()
                }
                .map_err(|e| e.to_string())?;
            }
            let enabled = manager.is_enabled().map_err(|e| e.to_string())?;
            Ok(json!({"supported": true, "enabled": enabled}))
        }
        _ if action.starts_with("plugin:") => crate::windows::dispatch(&window, action, payload),
        _ if action.starts_with("update:") => crate::updates::dispatch(app, action, payload),
        _ => Err("Unknown desktop action".into()),
    }
}

/// Open a backend page (e.g. an attachment or `api/file`) in an in-app window that shares
/// the main window's session cookie; other origins keep going to the system browser.
pub fn open_page(app: &AppHandle, url: tauri::Url) -> Result<(), String> {
    static NEXT: AtomicUsize = AtomicUsize::new(0);
    let origin = url.origin();
    let label = format!("page-{}", NEXT.fetch_add(1, Ordering::Relaxed));
    tauri::WebviewWindowBuilder::new(app, label, tauri::WebviewUrl::External(url))
        .title("GA Harness")
        .inner_size(1000.0, 760.0)
        .disable_drag_drop_handler()
        .on_navigation(move |target| {
            if target.origin() == origin {
                return true;
            }
            crate::open_external(target);
            false
        })
        .on_new_window(|target, _| {
            crate::open_external(&target);
            tauri::webview::NewWindowResponse::Deny
        })
        .build()
        .map(|_| ())
        .map_err(|e| e.to_string())
}

pub fn restart(app: &AppHandle, force: bool) -> Result<Value, String> {
    if !force && running(app)? {
        return Ok(json!({"busy": true}));
    }
    app.request_restart();
    Ok(json!({"ok": true}))
}
