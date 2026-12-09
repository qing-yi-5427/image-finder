#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]
mod backend;
use backend::Backend;
use serde_json::{json, Value};
use std::{fs, path::PathBuf, sync::Arc};
use tauri::{
    http::{Request, Response},
    Manager, WebviewUrl, WebviewWindow, WebviewWindowBuilder,
};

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
    tauri::async_runtime::spawn_blocking(move || {
        service.call(json!({"method":method,"payload":payload}))
    })
    .await
    .map_err(|e| e.to_string())?
}
fn image_response(
    request: Request<Vec<u8>>,
    service: &Backend,
) -> Result<Response<Vec<u8>>, String> {
    if request.method() != tauri::http::Method::GET {
        return Err("Unsupported image request".into());
    }
    let raw = request.uri().path().trim_start_matches('/');
    let id = percent_encoding::percent_decode_str(raw)
        .decode_utf8()
        .map_err(|e| e.to_string())?;
    if id.is_empty() || id.contains('/') || id.contains('\\') {
        return Err("Invalid image ID".into());
    }
    let original = request
        .uri()
        .query()
        .unwrap_or("")
        .split('&')
        .any(|item| item == "variant=original");
    let item=service.call(json!({"kind":"image","fileId":id.as_ref(),"variant":if original {"original"} else {"thumbnail"}}))?;
    let path = item["path"].as_str().ok_or("Missing image")?;
    let bytes = fs::read(path).map_err(|_| "Image unavailable")?;
    Response::builder()
        .header(
            "Content-Type",
            mime_guess::from_path(path).first_or_octet_stream().as_ref(),
        )
        .body(bytes)
        .map_err(|e| e.to_string())
}
fn main() {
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
    let application = tauri::Builder::default()
        .manage(Arc::clone(&service))
        .invoke_handler(tauri::generate_handler![dispatch])
        .register_asynchronous_uri_scheme_protocol("ifimage", |context, request, responder| {
            let service = Arc::clone(context.app_handle().state::<Arc<Backend>>().inner());
            tauri::async_runtime::spawn_blocking(move || {
                let response = image_response(request, &service)
                    .unwrap_or_else(|_| Response::builder().status(404).body(Vec::new()).unwrap());
                responder.respond(response);
            });
        })
        .setup(move |app| {
            WebviewWindowBuilder::new(app, "main", WebviewUrl::App("index.html".into()))
                .title("Image Finder")
                .inner_size(1200.0, 800.0)
                .decorations(false)
                .data_directory(data.join("webview"))
                .initialization_script(include_str!("bridge.js"))
                .build()?;
            Ok(())
        })
        .build(tauri::generate_context!())
        .expect("Windows host initialization failed");
    application.run(move |_, event| {
        if matches!(event, tauri::RunEvent::Exit) {
            service.stop()
        }
    });
}
