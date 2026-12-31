#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod backend;
mod bridge;
mod install;
mod migration;
mod updates;
mod windows;

use backend::{Backend, StartupStatus};
use std::{
    fs,
    sync::{
        atomic::{AtomicBool, Ordering},
        Arc, Mutex,
    },
    thread,
    time::{Duration, Instant},
};
use tauri::{
    menu::{Menu, MenuItem},
    tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent},
    Manager, RunEvent, WebviewUrl, WebviewWindowBuilder, WindowEvent,
};

#[derive(Default)]
struct Runtime {
    backend_url: Mutex<Option<tauri::Url>>,
    backend_token: Mutex<Option<String>>,
    worker: Mutex<Option<thread::JoinHandle<()>>>,
    status: Mutex<StartupStatus>,
    /// Last time a re-shown startup page was sent back to the backend.
    resumed: Mutex<Option<Instant>>,
    quitting: AtomicBool,
    ready_to_exit: AtomicBool,
}

/// Entry URL that hands the session token to the backend; it answers with a cookie and a
/// redirect to `/`, so the token never stays in the address bar.
fn backend_entry(base: &tauri::Url, token: &str) -> tauri::Url {
    let mut url = base.clone();
    url.query_pairs_mut().append_pair("gah_token", token);
    url
}

/// Where the bundled startup page should go when it is shown again after the backend is
/// already up (a reload or a WebView recovery can bring it back). `None` while starting or
/// after a failure, so the page keeps showing progress or the error.
fn resume_target(
    error: Option<&str>,
    base: Option<&tauri::Url>,
    token: Option<&str>,
) -> Option<tauri::Url> {
    match (error, base, token) {
        (None, Some(base), Some(token)) => Some(backend_entry(base, token)),
        _ => None,
    }
}

const RESUME_RETRY: Duration = Duration::from_secs(3);

fn resume_due(last: Option<Instant>, now: Instant) -> bool {
    last.map_or(true, |last| {
        now.saturating_duration_since(last) >= RESUME_RETRY
    })
}

#[tauri::command]
fn startup_status(
    window: tauri::WebviewWindow,
    state: tauri::State<'_, Arc<Runtime>>,
) -> StartupStatus {
    let status = state.status.lock().unwrap().clone();
    if window.label() == "main" {
        let base = state.backend_url.lock().unwrap().clone();
        let token = state.backend_token.lock().unwrap().clone();
        // The supervisor navigates only once per backend; re-send a startup page that polls
        // after that (issue #13) instead of leaving it on the last progress line.
        if let Some(url) = resume_target(status.error.as_deref(), base.as_ref(), token.as_deref()) {
            // The page keeps polling until the navigation commits; re-issuing it every poll
            // would restart a slow load forever.
            let mut resumed = state.resumed.lock().unwrap();
            if resume_due(*resumed, Instant::now()) {
                *resumed = Some(Instant::now());
                let _ = window.navigate(url);
            }
        }
    }
    status
}

fn show_main(app: &tauri::AppHandle) {
    if let Some(window) = app.get_webview_window("main") {
        let _ = window.unminimize();
        let _ = window.show();
        let _ = window.set_focus();
        let _ = window.request_user_attention(None);
        windows::emit_all(app);
    }
}

/// Open the running backend in the default browser, already signed in (issue #46). Falls back to
/// the main window, which shows the progress or the error, while there is no usable backend.
fn open_in_browser(app: &tauri::AppHandle) {
    let state = app.state::<Arc<Runtime>>();
    let error = state.status.lock().unwrap().error.clone();
    let base = state.backend_url.lock().unwrap().clone();
    let token = state.backend_token.lock().unwrap().clone();
    match resume_target(error.as_deref(), base.as_ref(), token.as_deref()) {
        Some(url) => open_external(&url),
        None => show_main(app),
    }
}

fn tray_menu(app: &tauri::AppHandle) -> tauri::Result<Menu<tauri::Wry>> {
    let english = app
        .state::<install::Paths>()
        .settings
        .lock()
        .unwrap()
        .language
        == "en";
    let show = MenuItem::with_id(
        app,
        "show",
        if english {
            "Show GA Harness"
        } else {
            "显示 GA Harness"
        },
        true,
        None::<&str>,
    )?;
    let browser = MenuItem::with_id(
        app,
        "browser",
        if english {
            "Open in browser"
        } else {
            "在浏览器中打开"
        },
        true,
        None::<&str>,
    )?;
    let update = MenuItem::with_id(
        app,
        "updates",
        if english { "Updates" } else { "更新" },
        true,
        None::<&str>,
    )?;
    let quit = MenuItem::with_id(
        app,
        "quit",
        if english { "Quit" } else { "退出" },
        true,
        None::<&str>,
    )?;
    let menu = Menu::with_items(app, &[&show, &browser, &update])?;
    for (key, label) in windows::tray_entries(app) {
        menu.append(&MenuItem::with_id(
            app,
            format!("plugin:{key}"),
            label,
            true,
            None::<&str>,
        )?)?;
    }
    menu.append(&quit)?;
    Ok(menu)
}

fn refresh_tray(app: &tauri::AppHandle) -> Result<(), String> {
    if let Some(tray) = app.tray_by_id("main") {
        tray.set_menu(Some(tray_menu(app).map_err(|e| e.to_string())?))
            .map_err(|e| e.to_string())?;
    }
    Ok(())
}

fn guarded_quit(app: tauri::AppHandle) {
    use tauri_plugin_dialog::{DialogExt, MessageDialogButtons, MessageDialogKind};
    let state = app.state::<Arc<Runtime>>();
    if state.quitting.load(Ordering::Acquire) {
        return;
    }
    let has_backend = state.backend_url.lock().unwrap().is_some();
    if has_backend && !matches!(bridge::running(&app), Ok(false)) {
        let english = app
            .state::<install::Paths>()
            .settings
            .lock()
            .unwrap()
            .language
            == "en";
        let text = if english {
            "Tasks may still be running. Quit anyway?"
        } else {
            "可能还有运行中的任务。仍要退出吗？"
        };
        if !app
            .dialog()
            .message(text)
            .kind(MessageDialogKind::Warning)
            .buttons(MessageDialogButtons::OkCancel)
            .blocking_show()
        {
            return;
        }
    }
    app.exit(0);
}

fn setup_tray(app: &tauri::AppHandle) -> tauri::Result<()> {
    let menu = tray_menu(app)?;
    TrayIconBuilder::with_id("main")
        .icon(tauri::image::Image::from_bytes(include_bytes!(
            "../icons/icon.png"
        ))?)
        .tooltip("GA Harness")
        .menu(&menu)
        .show_menu_on_left_click(false)
        .on_menu_event(|app, event| match event.id.as_ref() {
            "show" => show_main(app),
            "browser" => open_in_browser(app),
            "quit" => {
                let app = app.clone();
                tauri::async_runtime::spawn_blocking(move || guarded_quit(app));
            }
            "updates" => {
                show_main(app);
                if let Some(window) = app.get_webview_window("main") {
                    bridge::emit(&window, "update:open", &serde_json::json!({}));
                }
            }
            id if id.starts_with("plugin:") => {
                let key = id[7..].to_string();
                let app = app.clone();
                tauri::async_runtime::spawn_blocking(move || {
                    let _ = windows::open(&app, &key);
                });
            }
            _ => {}
        })
        .on_tray_icon_event(|tray, event| {
            if let TrayIconEvent::Click {
                button: MouseButton::Left,
                button_state: MouseButtonState::Up,
                ..
            } = event
            {
                show_main(tray.app_handle());
            }
        })
        .build(app)?;
    Ok(())
}

fn open_external(url: &tauri::Url) {
    if !matches!(url.scheme(), "http" | "https" | "mailto") {
        return;
    }
    #[cfg(windows)]
    let mut command = {
        let mut command = std::process::Command::new("rundll32.exe");
        command.args(["url.dll,FileProtocolHandler", url.as_str()]);
        command
    };
    #[cfg(target_os = "macos")]
    let mut command = {
        let mut command = std::process::Command::new("open");
        command.arg(url.as_str());
        command
    };
    #[cfg(all(unix, not(target_os = "macos")))]
    let mut command = {
        let mut command = std::process::Command::new("xdg-open");
        command.arg(url.as_str());
        command
    };
    backend::hide_console(&mut command);
    if let Ok(mut child) = command.spawn() {
        thread::spawn(move || {
            let _ = child.wait();
        });
    }
}

fn supervise(app: tauri::AppHandle, state: Arc<Runtime>, startup_url: tauri::Url) {
    let paths = app.state::<install::Paths>();
    let candidate = updates::code(&app);
    let published = std::cell::Cell::new(false);
    let attempt = |code: Option<&(semver::Version, std::path::PathBuf)>| -> Result<(), String> {
        if state.quitting.load(Ordering::Acquire) {
            return Ok(());
        }
        let mut backend = Backend::start(
            &paths,
            code.map(|(_, p)| p.clone())
                .unwrap_or_else(|| paths.code_dir()),
        )?;
        state.status.lock().unwrap().log_file = backend.log_file.display().to_string();
        let started = Instant::now();
        let mut last_change = Instant::now();
        let mut last_progress = String::new();
        let mut loaded = false;
        loop {
            if state.quitting.load(Ordering::Acquire) {
                return Ok(());
            }
            backend.check_running()?;
            if !loaded {
                if let Some(ready) = backend.ready() {
                    let url = tauri::Url::parse(&ready.url).map_err(|e| e.to_string())?;
                    if url.scheme() != "http"
                        || url.host_str() != Some("127.0.0.1")
                        || url.port().is_none()
                        || ready.pid == 0
                    {
                        return Err("后端返回了无效的本机地址。".into());
                    }
                    let origin = url.origin().ascii_serialization();
                    app.add_capability(
                        tauri::ipc::CapabilityBuilder::new("gah-backend")
                            .local(false)
                            .remote(format!("{origin}/*"))
                            .window("main")
                            .window("gah-plugin-*")
                            .permission("allow-desktop-call"),
                    )
                    .map_err(|e| e.to_string())?;
                    *state.backend_url.lock().unwrap() = Some(url.clone());
                    *state.backend_token.lock().unwrap() = Some(backend.token.clone());
                    {
                        let mut status = state.status.lock().unwrap();
                        status.stage = "正在进入主界面".into();
                        status.detail = String::new();
                    }
                    app.get_webview_window("main")
                        .ok_or("主窗口已关闭")?
                        .navigate(backend_entry(&url, &backend.token))
                        .map_err(|e| e.to_string())?;
                    *paths.running.lock().unwrap() = Some(paths.next());
                    updates::running(&app, code.map(|(version, _)| version.clone()));
                    published.set(true);
                    loaded = true;
                } else {
                    if let Ok(raw) = fs::read_to_string(&backend.progress_file) {
                        if raw != last_progress {
                            last_progress = raw;
                            last_change = Instant::now();
                            if let Ok(progress) =
                                serde_json::from_str::<serde_json::Value>(&last_progress)
                            {
                                let mut status = state.status.lock().unwrap();
                                status.stage =
                                    progress["stage"].as_str().unwrap_or("正在启动").into();
                                status.detail = progress["detail"].as_str().unwrap_or("").into();
                            }
                        }
                    }
                    if last_change.elapsed() > Duration::from_secs(120)
                        || started.elapsed() > Duration::from_secs(600)
                    {
                        return Err("Python 后端启动超时，请查看后端日志。".into());
                    }
                }
            }
            thread::sleep(Duration::from_millis(250));
        }
    };
    let clear_backend = || {
        *state.backend_url.lock().unwrap() = None;
        *state.backend_token.lock().unwrap() = None;
        *paths.running.lock().unwrap() = None;
        updates::running(&app, None);
        windows::close_all(&app);
    };
    let mut result = attempt(candidate.as_ref());
    clear_backend();
    if candidate.is_some()
        && result.is_err()
        && !published.get()
        && !state.quitting.load(Ordering::Acquire)
    {
        if let Err(error) = updates::reject_staged(&app) {
            eprintln!("Could not clear staged update: {error}");
        }
        result = attempt(None);
        clear_backend();
    }
    if let Err(error) = result {
        if state.quitting.load(Ordering::Acquire) {
            return;
        }
        state.status.lock().unwrap().error = Some(error);
        if let Some(window) = app.get_webview_window("main") {
            let _ = window.navigate(startup_url);
        }
    }
}

fn join_backend(state: &Runtime) {
    let worker = state.worker.lock().unwrap().take();
    if let Some(worker) = worker {
        let _ = worker.join();
    }
}

fn install_shell(
    app: &tauri::AppHandle,
    update: tauri_plugin_updater::Update,
    bytes: Vec<u8>,
) -> Result<(), String> {
    use tauri_plugin_dialog::{DialogExt, MessageDialogKind};

    let state = app.state::<Arc<Runtime>>();
    if state.quitting.swap(true, Ordering::AcqRel) {
        return Err("The desktop shell is already shutting down".into());
    }
    // Windows may exit directly from Update::install. On macOS/Linux the installer can
    // replace the resources containing the running Python interpreter.
    join_backend(&state);
    let result = update.install(bytes).map_err(|e| e.to_string());
    if let Err(error) = &result {
        let english = app
            .state::<install::Paths>()
            .settings
            .lock()
            .unwrap()
            .language
            == "en";
        let title = if english {
            "Shell update failed"
        } else {
            "桌面壳更新失败"
        };
        app.dialog()
            .message(error.as_str())
            .title(title)
            .kind(MessageDialogKind::Error)
            .blocking_show();
    }
    // Re-launch even on a recoverable installer error: the Python child was already stopped.
    state.ready_to_exit.store(true, Ordering::Release);
    app.request_restart();
    result
}

fn register_shortcut(app: &tauri::AppHandle) {
    use tauri_plugin_global_shortcut::{GlobalShortcutExt, ShortcutState};
    let keys = if cfg!(target_os = "macos") {
        "Command+Shift+Space"
    } else {
        "Control+Shift+Space"
    };
    let _ = app.global_shortcut().on_shortcut(keys, |app, _, event| {
        if event.state == ShortcutState::Pressed {
            show_main(app);
        }
    });
}

fn main() {
    let runtime = Arc::new(Runtime::default());
    let state = runtime.clone();
    let builder = tauri::Builder::default()
        .plugin(tauri_plugin_single_instance::init(|app, _, _| {
            show_main(app)
        }))
        .plugin(tauri_plugin_dialog::init())
        .plugin(tauri_plugin_opener::init())
        // Keep the existing login-item identity; Electron already uses the public product name.
        .plugin(
            tauri_plugin_autostart::Builder::new()
                .app_name("GA Harness Tauri Preview")
                .arg("--autostart")
                .build(),
        )
        .plugin(tauri_plugin_notification::init())
        .plugin(tauri_plugin_global_shortcut::Builder::new().build());
    // Unsigned builds carry no `plugins.updater` config; registering the plugin there panics at startup.
    let builder = if updates::native_enabled() {
        builder.plugin(tauri_plugin_updater::Builder::new().build())
    } else {
        builder
    };
    let app = builder
        .manage(runtime)
        .manage(windows::Windows::default())
        .manage(updates::Updates::default())
        .invoke_handler(tauri::generate_handler![
            startup_status,
            bridge::desktop_call
        ])
        .on_menu_event(|app, event| bridge::on_menu_event(app, event.id().as_ref()))
        .setup(move |app| {
            let resources = app
                .path()
                .resource_dir()?
                .join("runtime/py/ga_harness/cli.py");
            if resources.is_file() {
                if let Err(error) = migration::import_on_first_launch(app.handle()) {
                    use tauri_plugin_dialog::{DialogExt, MessageDialogButtons, MessageDialogKind};
                    // Creating even the error WebView can populate the import destination.
                    // Keep the pending handoff intact and retry from the start of setup.
                    let handle = app.handle().clone();
                    app.dialog()
                        .message(format!(
                            "Electron 数据导入未完成。\n\n{error}\n\n处理上述问题后，选择“确定”重试，或选择“取消”退出。"
                        ))
                        .title("GA Harness")
                        .kind(MessageDialogKind::Error)
                        .buttons(MessageDialogButtons::OkCancel)
                        .show(move |retry| {
                            if retry {
                                handle.request_restart();
                            } else {
                                handle.exit(1);
                            }
                        });
                    return Ok(());
                }
            }
            app.manage(install::Paths::new(app.handle())?);
            setup_tray(app.handle())?;
            register_shortcut(app.handle());
            updates::background(app.handle().clone());
            let navigation_state = state.clone();
            let popup_state = state.clone();
            let popup_app = app.handle().clone();
            let window =
                WebviewWindowBuilder::new(app, "main", WebviewUrl::App("index.html".into()))
                    .title("GA Harness")
                    .inner_size(1280.0, 860.0)
                    .min_inner_size(640.0, 480.0)
                    .visible(!std::env::args().any(|arg| arg == "--autostart"))
                    .initialization_script(bridge::script(true))
                    // Let files dropped from the OS reach the page as HTML5 drag events
                    // (chat attachments); Tauri's native handler would swallow them.
                    .disable_drag_drop_handler()
                    .on_navigation(move |url| {
                        let startup = matches!(
                            (url.scheme(), url.host_str(), url.port()),
                            ("tauri", Some("localhost"), None)
                                | ("http", Some("tauri.localhost"), None)
                        );
                        let backend = navigation_state
                            .backend_url
                            .lock()
                            .unwrap()
                            .as_ref()
                            .is_some_and(|base| base.origin() == url.origin());
                        if startup || backend {
                            return true;
                        }
                        open_external(url);
                        false
                    })
                    .on_new_window(move |url, _| {
                        // Backend pages need the session cookie the system browser lacks.
                        let same = popup_state
                            .backend_url
                            .lock()
                            .unwrap()
                            .as_ref()
                            .is_some_and(|base| base.origin() == url.origin());
                        if same {
                            let app = popup_app.clone();
                            thread::spawn(move || {
                                let _ = bridge::open_page(&app, url);
                            });
                        } else {
                            open_external(&url);
                        }
                        tauri::webview::NewWindowResponse::Deny
                    })
                    .build()?;
            let close_state = state.clone();
            let close_window = window.clone();
            window.on_window_event(move |event| match event {
                WindowEvent::Focused(focused) => {
                    if *focused {
                        let _ = close_window.request_user_attention(None);
                    }
                    windows::emit_all(close_window.app_handle());
                }
                WindowEvent::Resized(size) if size.width == 0 && size.height == 0 => {
                    windows::set_main_web_focused(close_window.app_handle(), false);
                }
                WindowEvent::CloseRequested { api, .. } => {
                    if !close_state.quitting.load(Ordering::Acquire) {
                        api.prevent_close();
                        let _ = close_window.hide();
                        windows::set_main_web_focused(close_window.app_handle(), false);
                    }
                }
                _ => {}
            });
            // WebView2 may still report about:blank before its initial navigation commits.
            let startup_url = tauri::Url::parse(if cfg!(windows) {
                "http://tauri.localhost/"
            } else {
                "tauri://localhost/"
            })?;
            let handle = app.handle().clone();
            let worker_state = state.clone();
            *state.worker.lock().unwrap() = Some(thread::spawn(move || {
                supervise(handle, worker_state, startup_url)
            }));
            Ok(())
        })
        .build(tauri::generate_context!())
        .expect("无法创建 Tauri 应用");
    app.run(|app, event| {
        if let RunEvent::ExitRequested { api, code, .. } = event {
            let state = app.state::<Arc<Runtime>>().inner().clone();
            if state.ready_to_exit.load(Ordering::Acquire) {
                return;
            }
            api.prevent_exit();
            if !state.quitting.swap(true, Ordering::AcqRel) {
                let handle = app.clone();
                let worker = state.worker.lock().unwrap().take();
                thread::spawn(move || {
                    if let Some(worker) = worker {
                        let _ = worker.join();
                    }
                    state.ready_to_exit.store(true, Ordering::Release);
                    if code == Some(tauri::RESTART_EXIT_CODE) {
                        handle.restart();
                    } else {
                        handle.exit(code.unwrap_or(0));
                    }
                });
            }
        }
    });
}

#[cfg(test)]
mod tests {
    use super::*;

    fn base() -> tauri::Url {
        tauri::Url::parse("http://127.0.0.1:53014/").unwrap()
    }

    #[test]
    fn backend_entry_carries_token() {
        let url = backend_entry(&base(), "a b&c");
        assert_eq!(url.origin(), base().origin());
        assert_eq!(url.path(), "/");
        let pairs: Vec<_> = url.query_pairs().into_owned().collect();
        assert_eq!(pairs, vec![("gah_token".to_string(), "a b&c".to_string())]);
    }

    #[test]
    fn startup_page_resumes_once_backend_is_ready() {
        // Issue #13: after ready, a reloaded startup page must be sent back to the backend.
        let url = resume_target(None, Some(&base()), Some("tok")).unwrap();
        assert_eq!(url, backend_entry(&base(), "tok"));
    }

    #[test]
    fn startup_page_stays_while_starting_or_failed() {
        assert!(resume_target(None, None, None).is_none());
        assert!(resume_target(None, Some(&base()), None).is_none());
        assert!(resume_target(Some("boom"), Some(&base()), Some("tok")).is_none());
    }

    #[test]
    fn resume_is_throttled_while_navigation_is_pending() {
        let now = Instant::now();
        assert!(resume_due(None, now));
        assert!(!resume_due(Some(now), now + Duration::from_millis(250)));
        assert!(resume_due(Some(now), now + RESUME_RETRY));
    }
}
