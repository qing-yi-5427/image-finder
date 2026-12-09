use crate::backend::Backend;
use serde::Deserialize;
use serde_json::value::RawValue;
use serde_json::{json, Value};
use std::io;
use std::os::windows::io::{AsRawHandle, FromRawHandle, OwnedHandle};
use std::sync::{Arc, Mutex};
use std::time::Duration;
use tauri::{Emitter, EventTarget, WebviewWindow};
use windows_sys::Win32::{
    Foundation::INVALID_HANDLE_VALUE,
    System::{
        Power::{
            PowerClearRequest, PowerCreateRequest, PowerRequestExecutionRequired, PowerSetRequest,
        },
        Threading::{POWER_REQUEST_CONTEXT_SIMPLE_STRING, REASON_CONTEXT, REASON_CONTEXT_0},
    },
};

struct AwakeRequest(OwnedHandle);

impl AwakeRequest {
    fn acquire() -> io::Result<Self> {
        let mut text: Vec<u16> = "Image Finder background tasks\0".encode_utf16().collect();
        let context = REASON_CONTEXT {
            Version: 0,
            Flags: POWER_REQUEST_CONTEXT_SIMPLE_STRING,
            Reason: REASON_CONTEXT_0 {
                SimpleReasonString: text.as_mut_ptr(),
            },
        };
        // The reason string only has to live through PowerCreateRequest.
        let raw = unsafe { PowerCreateRequest(&context) };
        if raw == INVALID_HANDLE_VALUE || raw.is_null() {
            return Err(io::Error::last_os_error());
        }
        let handle = unsafe { OwnedHandle::from_raw_handle(raw) };
        // Matches Chromium's prevent-app-suspension request; the display may sleep.
        if unsafe { PowerSetRequest(handle.as_raw_handle(), PowerRequestExecutionRequired) } == 0 {
            return Err(io::Error::last_os_error());
        }
        Ok(Self(handle))
    }
}

impl Drop for AwakeRequest {
    fn drop(&mut self) {
        unsafe { PowerClearRequest(self.0.as_raw_handle(), PowerRequestExecutionRequired) };
    }
}

#[derive(Default)]
struct Power {
    revision: u64,
    closed: bool,
    enabled: bool,
    error: Option<String>,
    request: Option<AwakeRequest>,
}

#[derive(Default)]
pub struct Desktop(Mutex<Power>);

#[derive(Default, Deserialize)]
#[serde(default, rename_all = "camelCase")]
struct TaskTick {
    power: Value,
    can_pause: Value,
    progress: Box<RawValue>,
    failure: Value,
}

impl Desktop {
    fn sync(&self, snapshot: &Value) -> Result<Value, String> {
        let revision = snapshot["revision"]
            .as_u64()
            .ok_or("Missing power revision")?;
        let enabled = snapshot["enabled"]
            .as_bool()
            .ok_or("Missing power preference")?;
        let requested = snapshot["requested"]
            .as_bool()
            .ok_or("Missing power demand")?;
        let mut power = self.0.lock().unwrap();
        if power.closed {
            return Err("Window closed".into());
        }
        // Disk writes and periodic snapshots can finish out of order.
        if revision > power.revision {
            power.revision = revision;
            power.enabled = enabled;
            power.error = snapshot["error"].as_str().map(str::to_owned);
            if !enabled || !requested {
                power.request = None;
            } else if power.request.is_none() {
                match AwakeRequest::acquire() {
                    Ok(request) => power.request = Some(request),
                    Err(error) => power.error = Some(format!("无法阻止任务休眠：{error}")),
                }
            }
        }
        Ok(json!({"enabled":power.enabled,"active":power.request.is_some(),"error":power.error}))
    }

    pub fn power(
        &self,
        window: &WebviewWindow,
        backend: &Backend,
        method: &str,
        payload: Value,
    ) -> Result<Value, String> {
        let reply = backend.call(json!({"kind":"desktop","method":method,"payload":payload}))?;
        let status = self.sync(&reply["power"])?;
        if method == "power.set" {
            crate::tray::update(window, status["enabled"] == true, None);
            emit_power(window, &status);
        }
        if let Some(error) = reply["failure"].as_str() {
            return Err(error.to_owned());
        }
        Ok(status)
    }

    pub fn poll(self: &Arc<Self>, window: WebviewWindow, backend: Arc<Backend>) {
        let desktop = Arc::clone(self);
        std::thread::spawn(move || loop {
            std::thread::sleep(Duration::from_secs(1));
            if desktop.0.lock().unwrap().closed {
                break;
            }
            let _ = desktop.refresh(&window, &backend, "tick");
        });
    }

    pub fn refresh(
        &self,
        window: &WebviewWindow,
        backend: &Backend,
        method: &str,
    ) -> Result<(), String> {
        let raw = tauri::async_runtime::block_on(
            backend.call_raw_async(json!({"kind":"desktop","method":method})),
        )?;
        let tick: TaskTick = serde_json::from_str(raw.get()).map_err(|e| e.to_string())?;
        drop(raw);
        let status = self.sync(&tick.power)?;
        crate::tray::update(window, status["enabled"] == true, tick.can_pause.as_bool());
        emit_power(window, &status);
        // Only the WebView consumes progress. Transfer its validated JSON buffer
        // directly so the host does not rebuild the full root list every second.
        let _ = window.emit_str_to(
            EventTarget::webview_window("main"),
            "image-finder-progress",
            String::from(Box::<str>::from(tick.progress)),
        );
        if let Some(error) = tick.failure.as_str() {
            return Err(error.to_owned());
        }
        Ok(())
    }

    pub fn close(&self) {
        let mut power = self.0.lock().unwrap();
        power.closed = true;
        power.request = None;
    }
}

fn emit_power(window: &WebviewWindow, status: &Value) {
    let _ = window.emit_to(
        EventTarget::webview_window("main"),
        "image-finder-app-event",
        json!({"type":"power","status":status}),
    );
}

pub fn control(window: &WebviewWindow, payload: &Value) -> Result<Value, String> {
    let data = payload
        .as_object()
        .filter(|v| v.len() == 1)
        .ok_or("Malformed invocation payload")?;
    match data.get("action").and_then(Value::as_str) {
        Some("minimize") => window.minimize(),
        Some("maximize") => {
            if window.is_maximized().map_err(|e| e.to_string())? {
                window.unmaximize()
            } else {
                window.maximize()
            }
        }
        Some("close") => window.close(),
        _ => return Err("Malformed invocation payload".into()),
    }
    .map_err(|e| e.to_string())?;
    Ok(Value::Null)
}
