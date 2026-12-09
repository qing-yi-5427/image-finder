#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]
mod backend;
mod desktop;
mod dialogs;
mod image_stream;
mod source_session;
mod tray;
use backend::Backend;
use serde_json::{json, Value};
use std::{fs, path::PathBuf, sync::Arc};
use tauri::{Manager, WebviewUrl, WebviewWindow, WebviewWindowBuilder};

#[tauri::command]
async fn dispatch(
    window: WebviewWindow,
    method: String,
    payload: Value,
    backend: tauri::State<'_, Arc<Backend>>,
) -> Result<Value, String> {
    let url = window.url().map_err(|e| e.to_string())?;
    if window.label() != "main" || url.host_str() != Some("tauri.localhost") {
        return Err("Unauthorized window".into());
    }
    let service = Arc::clone(backend.inner());
    use tauri::async_runtime::spawn_blocking;
    let task = match method.as_str() {
        "window.control" => spawn_blocking(move || desktop::control(&window, &payload)),
        "tray.status" => {
            if payload.as_object().is_none_or(|data| !data.is_empty()) {
                return Err("Malformed invocation payload".into());
            }
            return Ok(json!({"exists":window.app_handle().tray_by_id(tray::ID).is_some()}));
        }
        "power.get" | "power.set" => spawn_blocking(move || {
            window
                .state::<Arc<desktop::Desktop>>()
                .power(&window, &service, &method, payload)
        }),
        _ => {
            let Some(picker) = dialogs::Picker::for_method(&method) else {
                return service
                    .call_async(json!({"method":method,"payload":payload}))
                    .await;
            };
            spawn_blocking(move || picker.invoke(&window, &service, &method, &payload))
        }
    };
    task.await.map_err(|e| e.to_string())?
}
pub fn app_context() -> tauri::Context<tauri::Wry> {
    tauri::generate_context!()
}

fn main() {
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
    let data = std::env::var_os("IMAGE_FINDER_PROBE_DATA")
        .map(PathBuf::from)
        .unwrap_or_else(|| {
            PathBuf::from(
                std::env::var_os("LOCALAPPDATA").expect("Missing local application directory"),
            )
            .join("Image Finder Tauri Probe")
        });
    fs::create_dir_all(&data).expect("Cannot create probe profile");
    let service = Arc::new(Backend::start(&runtime, &data).expect("Cannot start catalog service"));
    let desktop = Arc::new(desktop::Desktop::default());
    let application = tauri::Builder::default()
        .manage(Arc::clone(&service))
        .manage(Arc::clone(&desktop))
        .invoke_handler(tauri::generate_handler![dispatch])
        .setup(move |app| {
            let media = app.state::<Arc<Backend>>().media.clone();
            let media_bootstrap = media.bootstrap();
            let main_window =
                WebviewWindowBuilder::new(app, "main", WebviewUrl::App("index.html".into()))
                    .title("Image Finder")
                    .inner_size(1600.0, 1000.0)
                    .min_inner_size(800.0, 600.0)
                    .decorations(false)
                    .data_directory(data.join("webview"))
                    .on_web_resource_request(move |request, response| {
                        media.restrict_images(request, response)
                    })
                    .initialization_script(media_bootstrap)
                    .initialization_script(include_str!("bridge.js"))
                    .build()?;
            tray::install(app)?;
            app.state::<Arc<desktop::Desktop>>()
                .poll(main_window, app.state::<Arc<Backend>>().inner().clone());
            Ok(())
        })
        .build(app_context())
        .expect("Windows host initialization failed");
    application.run(move |_, event| {
        if matches!(event, tauri::RunEvent::Exit) {
            desktop.close();
            service.stop()
        }
    });
}
