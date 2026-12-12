#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]
mod backend;
mod desktop;
mod dialogs;
mod image_stream;
mod instance;
mod native_files;
mod pixiv_response;
mod sauce;
mod source_session;
mod storage_import;
mod tray;
use backend::Backend;
use serde_json::{json, Value};
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering::Relaxed};
use std::{fs, path::PathBuf, sync::Arc};
use tauri::ipc::{InvokeResponseBody, IpcResponse};
use tauri::{Manager, WebviewUrl, WebviewWindow, WebviewWindowBuilder};

fn json_reply(value: Value) -> Result<InvokeResponseBody, String> {
    value.body().map_err(|e| e.to_string())
}

fn authorize_main(window: &WebviewWindow) -> Result<(), String> {
    let url = window.url().map_err(|e| e.to_string())?;
    if window.label() != "main"
        || url.scheme() != "http"
        || url.host_str() != Some("tauri.localhost")
        || url.port().is_some()
        || !matches!(url.path(), "/" | "/index.html")
    {
        return Err("Unauthorized window".into());
    }
    Ok(())
}

#[tauri::command]
async fn image_base(
    window: WebviewWindow,
    backend: tauri::State<'_, Arc<Backend>>,
) -> Result<String, String> {
    authorize_main(&window)?;
    backend
        .media()
        .map(|media| media.base().to_owned())
        .map_err(|e| e.to_string())
}

#[tauri::command]
async fn dispatch(
    window: WebviewWindow,
    method: String,
    payload: Value,
    backend: tauri::State<'_, Arc<Backend>>,
) -> Result<InvokeResponseBody, String> {
    authorize_main(&window)?;
    let service = Arc::clone(backend.inner());
    use tauri::async_runtime::spawn_blocking;
    if matches!(
        method.as_str(),
        "sauce.configure" | "sauce.status" | "sauce.resume"
    ) {
        return spawn_blocking(move || {
            window
                .state::<sauce::SauceStore>()
                .invoke(&service, &method, &payload)
        })
        .await
        .map_err(|e| e.to_string())?
        .and_then(json_reply);
    }
    let task = match method.as_str() {
        "files.open"
        | "files.reveal"
        | "files.copy"
        | "files.copyImage"
        | "files.trash"
        | "files.drag"
        | "files.openSource"
        | "sauce.openCandidate" => {
            return native_files::invoke(window, service, method, payload)
                .await
                .and_then(json_reply);
        }
        "window.control" => spawn_blocking(move || desktop::control(&window, &payload)),
        "tray.status" => {
            if payload.as_object().is_none_or(|data| !data.is_empty()) {
                return Err("Malformed invocation payload".into());
            }
            return json_reply(
                json!({"exists":window.app_handle().tray_by_id(tray::ID).is_some()}),
            );
        }
        "power.get" | "power.set" => spawn_blocking(move || {
            window
                .state::<Arc<desktop::Desktop>>()
                .power(&window, &service, &method, payload)
        }),
        _ => {
            let Some(picker) = dialogs::Picker::for_method(&method) else {
                let mut request = json!({"method":method});
                request["payload"] = payload;
                return service
                    .call_raw_async(request)
                    .await
                    .map(|raw| InvokeResponseBody::Json(String::from(Box::<str>::from(raw))));
            };
            spawn_blocking(move || picker.invoke(&window, &service, &method, &payload))
        }
    };
    task.await.map_err(|e| e.to_string())?.and_then(json_reply)
}
pub fn app_context() -> tauri::Context<tauri::Wry> {
    tauri::generate_context!()
}

fn directory_argument(prefix: &str) -> Option<PathBuf> {
    std::env::args_os().skip(1).find_map(|arg| {
        let value = arg.to_str()?.strip_prefix(prefix)?;
        (!value.is_empty()).then(|| PathBuf::from(value))
    })
}

const WEBVIEW_ERROR: &str =
    "无法启动 Microsoft Edge WebView2。请安装或修复 WebView2 运行时后重试。";
const SERVICE_ERROR: &str =
    "无法启动本地图片服务。请检查程序文件是否完整，或重新安装 Image Finder。";

fn startup_error(message: &str) -> ! {
    use windows_sys::Win32::UI::WindowsAndMessaging::{
        MessageBoxW, MB_ICONERROR, MB_OK, MB_TASKMODAL,
    };
    let message: Vec<_> = message.encode_utf16().chain([0]).collect();
    let title: Vec<_> = "Image Finder".encode_utf16().chain([0]).collect();
    unsafe {
        MessageBoxW(
            std::ptr::null_mut(),
            message.as_ptr(),
            title.as_ptr(),
            MB_OK | MB_ICONERROR | MB_TASKMODAL,
        );
    }
    std::process::exit(1)
}

// The UI thread advances on each transition: odd generations are minimized.
// A timer or a DOM reply from a previous minimize cannot apply to a later one.
#[derive(Default)]
struct MainMemory {
    generation: AtomicU64,
    low: AtomicBool,
}

impl MainMemory {
    fn transition(&self, minimized: bool) -> Option<u64> {
        let previous = self.generation.load(Relaxed);
        if (previous % 2 == 1) == minimized {
            // Retry a failed Normal hint on a subsequent resize or focus.
            return (!minimized && self.low.load(Relaxed)).then_some(previous);
        }
        let next = previous.wrapping_add(1);
        self.generation.store(next, Relaxed);
        Some(next)
    }

    fn current(&self, generation: u64, minimized: bool) -> bool {
        (generation % 2 == 1) == minimized && self.generation.load(Relaxed) == generation
    }

    fn accepts_gallery(&self, generation: u64, reply: &str) -> bool {
        reply == "true" && self.current(generation, true)
    }

    fn apply(self: &Arc<Self>, window: &WebviewWindow, generation: u64, hwnd: isize) {
        use webview2_com::Microsoft::Web::WebView2::Win32::{
            ICoreWebView2_19, COREWEBVIEW2_MEMORY_USAGE_TARGET_LEVEL_LOW,
            COREWEBVIEW2_MEMORY_USAGE_TARGET_LEVEL_NORMAL,
        };
        use windows::core::Interface;

        let state = self.clone();
        let _ = window.with_webview(move |view| unsafe {
            let minimized = iconic(hwnd);
            if !state.current(generation, minimized) || state.low.load(Relaxed) == minimized {
                return;
            }
            let Ok(core) = view
                .controller()
                .CoreWebView2()
                .and_then(|v| v.cast::<ICoreWebView2_19>())
            else {
                return; // Older runtimes do not expose the memory hint.
            };
            let target = if minimized {
                COREWEBVIEW2_MEMORY_USAGE_TARGET_LEVEL_LOW
            } else {
                COREWEBVIEW2_MEMORY_USAGE_TARGET_LEVEL_NORMAL
            };
            if core.SetMemoryUsageTargetLevel(target).is_ok() {
                state.low.store(minimized, Relaxed);
            }
        });
    }
}

fn iconic(hwnd: isize) -> bool {
    unsafe { windows_sys::Win32::UI::WindowsAndMessaging::IsIconic(hwnd as _) != 0 }
}

fn track_main_memory(window: &WebviewWindow) {
    // Restoring a zoomed original after trimming can require a full redraw.
    const GALLERY: &str = r#"window === window.top && location.origin === "http://tauri.localhost" &&
        (location.pathname === "/" || location.pathname === "/index.html") &&
        !!document.querySelector(".if-virtual-canvas") &&
        !document.querySelector('.if-viewer, [role="dialog"], .if-modal-overlay')"#;

    let Ok(hwnd) = window.hwnd() else { return };
    let hwnd = hwnd.0 as isize;
    let app = window.app_handle().clone();
    let state = Arc::new(MainMemory::default());
    window.on_window_event(move |event| {
        if matches!(event, tauri::WindowEvent::Destroyed) {
            let _ = state.transition(false);
            return;
        }
        if !matches!(
            event,
            tauri::WindowEvent::Resized(_) | tauri::WindowEvent::Focused(true)
        ) {
            return;
        }
        let minimized = iconic(hwnd);
        let Some(generation) = state.transition(minimized) else {
            return;
        };
        let Some(main) = app.get_webview_window("main") else {
            return;
        };
        if !minimized {
            if state.low.load(Relaxed) {
                state.apply(&main, generation, hwnd);
            }
            return;
        }
        let state = state.clone();
        tauri::async_runtime::spawn(async move {
            tokio::time::sleep(std::time::Duration::from_secs(3)).await;
            if !state.current(generation, true) {
                return;
            }
            let owner = main.clone();
            let _ = main.run_on_main_thread(move || {
                if !state.current(generation, iconic(hwnd)) || authorize_main(&owner).is_err() {
                    return;
                }
                let main = owner.clone();
                let _ = owner.eval_with_callback(GALLERY, move |reply| {
                    if state.accepts_gallery(generation, &reply) && authorize_main(&main).is_ok() {
                        state.apply(&main, generation, hwnd);
                    }
                });
            });
        });
    });
}

#[test]
fn only_minimize_and_restore_advance_the_memory_generation() {
    let state = MainMemory::default();
    assert_eq!(state.transition(false), None);
    let minimized = state.transition(true).unwrap();
    assert_eq!(state.transition(true), None);
    assert!(state.current(minimized, true));
    assert!(!state.current(minimized, false));
    let restored = state.transition(false).unwrap();
    assert!(state.current(restored, false));
    assert_eq!(state.transition(false), None);
}

#[test]
fn late_gallery_reply_cannot_trim_a_second_minimize() {
    let state = MainMemory::default();
    let first = state.transition(true).unwrap();
    let restored = state.transition(false).unwrap();
    assert!(!state.accepts_gallery(first, "true"));
    let second = state.transition(true).unwrap();
    assert!(!state.accepts_gallery(first, "true"));
    assert!(!state.current(restored, false));
    assert!(state.accepts_gallery(second, "true"));
    for reply in ["", "false", "null", r#""true""#] {
        assert!(!state.accepts_gallery(second, reply));
    }
}

#[test]
fn failed_normal_hint_is_retried_until_restored() {
    let state = MainMemory::default();
    state.transition(true).unwrap();
    state.low.store(true, Relaxed);
    let restored = state.transition(false).unwrap();
    assert_eq!(state.transition(false), Some(restored));
    state.low.store(false, Relaxed);
    assert_eq!(state.transition(false), None);
}

fn main() {
    if std::env::args_os().nth(1).as_deref() == Some(std::ffi::OsStr::new("--read-electron-ui")) {
        std::process::exit(storage_import::read_preferences());
    }
    if std::env::args_os().nth(1).as_deref() == Some(std::ffi::OsStr::new("--sauce-submit")) {
        if let Err(error) = sauce::submit() {
            println!("{}", json!({"error":error}));
        }
        return;
    }
    // The UI runs on its own thread. SQLite, thumbnail processing and AI also
    // have separate workers; this executor schedules short RPC continuations.
    let mut scheduler = tokio::runtime::Builder::new_multi_thread();
    if std::env::var_os("TOKIO_WORKER_THREADS").is_none() {
        let available = std::thread::available_parallelism().map_or(1, |count| count.get());
        scheduler.worker_threads(available.min(4));
    }
    let executor = scheduler
        .enable_all()
        .build()
        .expect("Cannot start async runtime");
    tauri::async_runtime::set(executor.handle().clone());
    if std::env::args_os().nth(1).as_deref() == Some(std::ffi::OsStr::new("--pixiv-session")) {
        std::process::exit(source_session::run());
    }
    let executable = std::env::current_exe().expect("Missing executable path");
    let runtime = std::env::var_os("IMAGE_FINDER_PROBE_RUNTIME")
        .map(PathBuf::from)
        .unwrap_or_else(|| executable.parent().unwrap().join("backend"));
    let user_data = directory_argument("--user-data-dir=");
    let data = user_data
        .clone()
        .or_else(|| std::env::var_os("IMAGE_FINDER_PROBE_DATA").map(PathBuf::from))
        .unwrap_or_else(|| {
            PathBuf::from(
                std::env::var_os("LOCALAPPDATA").expect("Missing local application directory"),
            )
            .join("Image Finder Tauri Probe")
        });
    let data = std::path::absolute(&data).expect("Cannot resolve app data directory");
    let profile = if user_data.is_some() {
        data.clone()
    } else {
        data.join("profile")
    };
    let catalog = directory_argument("--data-dir=").unwrap_or_else(|| data.join("catalog"));
    let catalog = std::path::absolute(catalog).expect("Cannot resolve catalog directory");
    fs::create_dir_all(&catalog).expect("Cannot create catalog directory");
    fs::create_dir_all(&profile).expect("Cannot create app profile");
    let Some(instance) =
        instance::acquire(&catalog, &profile).expect("Cannot lock catalog and profile")
    else {
        return;
    };
    // A stale installer registration need not mean a usable browser is present.
    if !matches!(tauri::webview_version(), Ok(version) if !version.is_empty()) {
        startup_error(WEBVIEW_ERROR);
    }
    let activation = Arc::clone(&instance);
    let service = Arc::new(
        Backend::start(&runtime, &data, &profile, &catalog)
            .unwrap_or_else(|_| startup_error(SERVICE_ERROR)),
    );
    let desktop = Arc::new(desktop::Desktop::default());
    let application = tauri::Builder::default()
        .manage(sauce::SauceStore::new(catalog))
        .manage(Arc::clone(&service))
        .manage(Arc::clone(&desktop))
        .invoke_handler(tauri::generate_handler![dispatch, image_base])
        .setup(move |app| {
            let backend = app.state::<Arc<Backend>>().inner().clone();
            let images = Arc::clone(&backend);
            let fail = |message: &str| -> ! {
                backend.stop();
                startup_error(message)
            };
            let main_window =
                WebviewWindowBuilder::new(app, "main", WebviewUrl::App("index.html".into()))
                    .title("Image Finder")
                    .inner_size(1600.0, 1000.0)
                    .min_inner_size(800.0, 600.0)
                    .decorations(false)
                    // A stalled service must not leave a blank, unresponsive window.
                    .visible(false)
                    .data_directory(data.join("webview"))
                    .on_web_resource_request(move |request, response| {
                        if matches!(request.uri().path(), "/" | "/index.html") {
                            match images.media() {
                                Ok(media) => media.restrict_images(response),
                                Err(_) => {
                                    *response.status_mut() =
                                        tauri::http::StatusCode::SERVICE_UNAVAILABLE;
                                    *response.body_mut() = std::borrow::Cow::Borrowed(&[]);
                                    response.headers_mut().remove("Content-Length");
                                }
                            }
                        }
                    })
                    .initialization_script(storage_import::bootstrap(&profile))
                    .initialization_script(include_str!("bridge.js"))
                    .build()
                    .unwrap_or_else(|_| fail(WEBVIEW_ERROR));
            if backend.media().is_err() {
                fail(SERVICE_ERROR);
            }
            for guard in activation.iter() {
                guard
                    .bind(&main_window)
                    .unwrap_or_else(|_| fail("无法注册窗口激活事件，请重新启动 Image Finder。"));
            }
            tray::install(app)
                .unwrap_or_else(|_| fail("无法创建托盘图标，请重新启动 Image Finder。"));
            track_main_memory(&main_window);
            main_window
                .show()
                .unwrap_or_else(|_| fail("无法显示主窗口，请重新启动 Image Finder。"));
            app.state::<Arc<desktop::Desktop>>()
                .poll(main_window, backend);
            Ok(())
        })
        .build(app_context())
        .unwrap_or_else(|_| {
            service.stop();
            startup_error("无法初始化 Image Finder 窗口，请检查系统环境并重试。")
        });
    application.run(move |_, event| {
        if matches!(event, tauri::RunEvent::Exit) {
            desktop.close();
            service.stop()
        }
    });
}
