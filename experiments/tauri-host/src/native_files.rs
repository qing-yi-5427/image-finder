mod clipboard;
mod recycle;
#[cfg(test)]
mod tests;

use crate::backend::Backend;
use serde_json::{json, Value};
use std::sync::{mpsc, Arc};
use tauri::WebviewWindow;
use windows::{
    core::{w, Result as WinResult, HSTRING, PCWSTR},
    Win32::{
        Foundation::HWND,
        System::{
            Com::{CoTaskMemFree, IDataObject},
            Ole::{OleInitialize, OleUninitialize, DROPEFFECT_COPY},
        },
        UI::{
            Controls::{
                TaskDialogIndirect, TASKDIALOGCONFIG, TASKDIALOGCONFIG_0, TASKDIALOG_BUTTON,
                TDF_ALLOW_DIALOG_CANCELLATION, TDF_POSITION_RELATIVE_TO_WINDOW, TD_WARNING_ICON,
            },
            Shell::{
                BHID_DataObject, Common::ITEMIDLIST, SHCreateShellItemArrayFromIDLists,
                SHDoDragDrop, SHOpenFolderAndSelectItems, SHParseDisplayName, ShellExecuteExW,
                SEE_MASK_FLAG_NO_UI, SEE_MASK_NOASYNC, SHELLEXECUTEINFOW,
            },
            WindowsAndMessaging::SW_SHOWNORMAL,
        },
    },
};

fn drag_icon(object: &IDataObject) -> WinResult<()> {
    use windows::Win32::{
        Foundation::{COLORREF, HINSTANCE, SIZE},
        Graphics::Gdi::DeleteObject,
        System::{
            Com::{CoCreateInstance, CLSCTX_INPROC_SERVER},
            LibraryLoader::GetModuleHandleW,
        },
        UI::{
            Shell::{CLSID_DragDropHelper, IDragSourceHelper, SHDRAGIMAGE},
            WindowsAndMessaging::{
                DestroyIcon, GetIconInfo, LoadImageW, HICON, ICONINFO, IDI_APPLICATION, IMAGE_ICON,
                LR_DEFAULTCOLOR,
            },
        },
    };
    unsafe {
        let helper: IDragSourceHelper =
            CoCreateInstance(&CLSID_DragDropHelper, None, CLSCTX_INPROC_SERVER)?;
        // tauri-winres embeds the product's original multi-resolution icon at ID 32512.
        let module = HINSTANCE(GetModuleHandleW(None)?.0);
        let icon = HICON(
            LoadImageW(
                Some(module),
                IDI_APPLICATION,
                IMAGE_ICON,
                32,
                32,
                LR_DEFAULTCOLOR,
            )?
            .0,
        );
        let mut info = ICONINFO::default();
        let loaded = GetIconInfo(icon, &mut info);
        let _ = DestroyIcon(icon);
        loaded?;
        let _ = DeleteObject(info.hbmMask.into());
        // The drag image manager assumes ownership of the color bitmap.
        helper.InitializeFromBitmap(
            &SHDRAGIMAGE {
                sizeDragImage: SIZE { cx: 32, cy: 32 },
                crColorKey: COLORREF(u32::MAX),
                hbmpDragImage: info.hbmColor,
                ..Default::default()
            },
            object,
        )
    }
}

struct Pidl(*mut ITEMIDLIST);
impl Pidl {
    fn parse(path: &str) -> WinResult<Self> {
        let mut ptr = std::ptr::null_mut();
        unsafe { SHParseDisplayName(&HSTRING::from(path), None, &mut ptr, 0, None)? };
        Ok(Self(ptr))
    }
}
impl Drop for Pidl {
    fn drop(&mut self) {
        unsafe { CoTaskMemFree(Some(self.0.cast())) };
    }
}

fn drag_object(paths: &[&str]) -> WinResult<IDataObject> {
    let items = paths
        .iter()
        .map(|p| Pidl::parse(p))
        .collect::<WinResult<Vec<_>>>()?;
    let ptrs = items.iter().map(|p| p.0.cast_const()).collect::<Vec<_>>();
    unsafe { SHCreateShellItemArrayFromIDLists(&ptrs)?.BindToHandler(None, &BHID_DataObject) }
}

fn confirm(owner: HWND, count: u64, failed: u64) -> WinResult<bool> {
    let title = HSTRING::from(format!("将 {count} 个原文件移到系统回收站？"));
    let mut explanation = String::from("收藏、评分和标签会保留。可在 Windows 回收站恢复原文件。");
    if failed > 0 {
        explanation.push_str(&format!("另有 {failed} 个文件不可用，将跳过。"));
    }
    let detail = HSTRING::from(explanation);
    let accept = HSTRING::from(format!("移到回收站（{count} 个文件）"));
    let buttons = [
        TASKDIALOG_BUTTON {
            nButtonID: 2,
            pszButtonText: w!("取消"),
        },
        TASKDIALOG_BUTTON {
            nButtonID: 100,
            pszButtonText: PCWSTR(accept.as_ptr()),
        },
    ];
    let config = TASKDIALOGCONFIG {
        cbSize: std::mem::size_of::<TASKDIALOGCONFIG>() as u32,
        hwndParent: owner,
        dwFlags: TDF_ALLOW_DIALOG_CANCELLATION | TDF_POSITION_RELATIVE_TO_WINDOW,
        pszWindowTitle: w!("移到回收站"),
        pszMainInstruction: PCWSTR(title.as_ptr()),
        pszContent: PCWSTR(detail.as_ptr()),
        Anonymous1: TASKDIALOGCONFIG_0 {
            pszMainIcon: TD_WARNING_ICON,
        },
        nDefaultButton: 2,
        cButtons: buttons.len() as u32,
        pButtons: buttons.as_ptr(),
        ..Default::default()
    };
    let mut clicked = 2;
    unsafe { TaskDialogIndirect(&config, Some(&mut clicked), None, None)? };
    Ok(clicked == 100)
}

fn shell_open(owner: HWND, path: &str) -> WinResult<()> {
    let file = HSTRING::from(path);
    let mut info = SHELLEXECUTEINFOW {
        cbSize: std::mem::size_of::<SHELLEXECUTEINFOW>() as u32,
        fMask: SEE_MASK_FLAG_NO_UI | SEE_MASK_NOASYNC,
        hwnd: owner,
        lpFile: PCWSTR(file.as_ptr()),
        nShow: SW_SHOWNORMAL.0,
        ..Default::default()
    };
    unsafe { ShellExecuteExW(&mut info) }
}

fn paths(argument: &Value) -> Result<Vec<&str>, String> {
    let items = argument.as_array().ok_or("Invalid file list")?;
    if items.is_empty() {
        return Err("Empty file list".into());
    }
    items
        .iter()
        .map(|p| p.as_str().ok_or_else(|| "Invalid path".into()))
        .collect()
}

pub(super) struct Apartment;
impl Apartment {
    pub(super) fn enter() -> WinResult<Self> {
        unsafe { OleInitialize(None)? };
        Ok(Self)
    }
}
impl Drop for Apartment {
    fn drop(&mut self) {
        unsafe { OleUninitialize() }
    }
}

fn execute(owner: HWND, action: &str, argument: &Value) -> Result<Value, String> {
    let path = || argument.as_str().ok_or("Invalid file action");
    let failure = |e: windows::core::Error| e.to_string();
    match action {
        "paths" => clipboard::write_paths(owner, &paths(argument)?, false)?,
        "files" => clipboard::write_paths(owner, &paths(argument)?, true)?,
        "image" => clipboard::write_image(owner, argument)?,
        "drag" => unsafe {
            let object = drag_object(&paths(argument)?).map_err(failure)?;
            let _ = drag_icon(&object); // Windows also supplies its standard fallback image.
            SHDoDragDrop(Some(owner), &object, None, DROPEFFECT_COPY).map_err(failure)?;
        },
        "reveal" => unsafe {
            SHOpenFolderAndSelectItems(Pidl::parse(path()?).map_err(failure)?.0, None, 0)
                .map_err(failure)?;
        },
        "open" | "external" => shell_open(owner, path()?).map_err(failure)?,
        "trash" => {
            recycle::file(owner, path()?).map_err(|e| format!("无法将原文件移到回收站：{e}"))?
        }
        "confirm" => {
            return confirm(
                owner,
                argument["count"].as_u64().ok_or("Invalid count")?,
                argument["failed"].as_u64().ok_or("Invalid count")?,
            )
            .map(Value::Bool)
            .map_err(failure)
        }
        _ => return Err("Unknown native file action".into()),
    }
    Ok(Value::Null)
}

fn native_step(window: &WebviewWindow, action: String, argument: Value) -> Result<Value, String> {
    if matches!(action.as_str(), "confirm" | "drag") {
        let (send, receive) = mpsc::sync_channel(1);
        let parent = window.clone();
        window
            .run_on_main_thread(move || {
                let result = parent
                    .hwnd()
                    .map_err(|e| e.to_string())
                    .and_then(|hwnd| execute(hwnd, &action, &argument));
                let _ = send.send(result);
            })
            .map_err(|e| e.to_string())?;
        return receive.recv().map_err(|e| e.to_string())?;
    }
    let _apartment = Apartment::enter().map_err(|e| e.to_string())?;
    execute(
        window.hwnd().map_err(|e| e.to_string())?,
        &action,
        &argument,
    )
}

fn run(
    window: &WebviewWindow,
    service: &Backend,
    method: &str,
    payload: Value,
) -> Result<Value, String> {
    let mut request = json!({"kind":"fileAction","method":method});
    request["payload"] = payload;
    let mut step = service.call(request)?;
    while let Some(token) = step["token"].as_u64() {
        let action = step["action"]
            .as_str()
            .ok_or("Invalid native action")?
            .to_owned();
        let outcome = native_step(window, action, step["argument"].take());
        let mut reply = json!({"kind":"fileReply","token":token});
        match outcome {
            Ok(value) => reply["value"] = value,
            Err(error) => reply["error"] = json!(error),
        }
        step = service.call(reply)?;
    }
    Ok(step["value"].take())
}

pub async fn invoke(
    window: WebviewWindow,
    service: Arc<Backend>,
    method: String,
    payload: Value,
) -> Result<Value, String> {
    // Serialize before issuing an RPC: another operation may stay at its
    // confirmation dialog for longer than the catalog request timeout.
    static QUEUE: tokio::sync::Mutex<()> = tokio::sync::Mutex::const_new(());
    let guard = if matches!(
        method.as_str(),
        "files.copy" | "files.copyImage" | "files.trash" | "files.open" | "files.reveal"
    ) {
        Some(QUEUE.lock().await)
    } else {
        None
    };
    tauri::async_runtime::spawn_blocking(move || {
        let _guard = guard;
        run(&window, &service, &method, payload)
    })
    .await
    .map_err(|e| e.to_string())?
}
