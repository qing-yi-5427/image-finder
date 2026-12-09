use crate::backend::Backend;
use serde_json::{json, Value};
use std::sync::mpsc;
use tauri::WebviewWindow;
use windows::{
    core::{w, Result as WinResult, HRESULT},
    Win32::{
        Foundation::{ERROR_CANCELLED, HWND},
        System::Com::{CoCreateInstance, CoTaskMemFree, CLSCTX_INPROC_SERVER},
        UI::Shell::{
            Common::COMDLG_FILTERSPEC, FileOpenDialog, FileSaveDialog, IFileDialog,
            FOS_FILEMUSTEXIST, FOS_FORCEFILESYSTEM, FOS_OVERWRITEPROMPT, FOS_PATHMUSTEXIST,
            FOS_PICKFOLDERS, SIGDN_FILESYSPATH,
        },
    },
};

#[derive(Clone, Copy)]
pub enum Picker {
    Folder,
    CacheFolder,
    AiFolder,
    Backup,
    Export,
    Restore,
    Ledger,
}

impl Picker {
    pub fn for_method(method: &str) -> Option<Self> {
        match method {
            "library.add" | "library.relocate" => Some(Self::Folder),
            "cache.select" => Some(Self::CacheFolder),
            "ai.environmentSelect" => Some(Self::AiFolder),
            "system.backup" => Some(Self::Backup),
            "system.export" => Some(Self::Export),
            "system.restore" => Some(Self::Restore),
            "sauce.importLedger" => Some(Self::Ledger),
            _ => None,
        }
    }

    fn choose(self, owner: HWND) -> WinResult<Option<String>> {
        // Tauri's main window thread owns an initialized STA. All its COM objects
        // are created and released there, while Windows runs the modal dialog.
        unsafe {
            let saving = matches!(self, Self::Backup | Self::Export);
            let class = if saving {
                &FileSaveDialog
            } else {
                &FileOpenDialog
            };
            let dialog: IFileDialog = CoCreateInstance(class, None, CLSCTX_INPROC_SERVER)?;
            let mut flags = dialog.GetOptions()? | FOS_FORCEFILESYSTEM | FOS_PATHMUSTEXIST;
            if matches!(self, Self::Folder | Self::CacheFolder | Self::AiFolder) {
                flags |= FOS_PICKFOLDERS;
                if matches!(self, Self::CacheFolder) {
                    dialog.SetTitle(w!(
                        "选择缓存存放位置（将在所选目录下创建独立隐藏缓存文件夹）"
                    ))?;
                } else if matches!(self, Self::AiFolder) {
                    dialog.SetTitle(w!(
                        "选择 AI 环境存放位置（将在所选目录下创建独立隐藏文件夹）"
                    ))?;
                }
            } else if saving {
                flags |= FOS_OVERWRITEPROMPT;
                let name = if matches!(self, Self::Backup) {
                    w!("catalog.sqlite")
                } else {
                    w!("catalog.json")
                };
                dialog.SetFileName(name)?;
            } else {
                flags |= FOS_FILEMUSTEXIST;
                let filter = if matches!(self, Self::Restore) {
                    COMDLG_FILTERSPEC {
                        pszName: w!("SQLite backup"),
                        pszSpec: w!("*.sqlite;*.db"),
                    }
                } else {
                    COMDLG_FILTERSPEC {
                        pszName: w!("SauceNAO 结果"),
                        pszSpec: w!("*.json"),
                    }
                };
                dialog.SetFileTypes(&[filter])?;
            }
            dialog.SetOptions(flags)?;
            if let Err(error) = dialog.Show(Some(owner)) {
                if error.code() == HRESULT::from_win32(ERROR_CANCELLED.0) {
                    return Ok(None);
                }
                return Err(error);
            }
            let item = dialog.GetResult()?;
            let name = item.GetDisplayName(SIGDN_FILESYSPATH)?;
            let result = name.to_string();
            CoTaskMemFree(Some(name.0.cast()));
            Ok(Some(result?))
        }
    }

    pub fn invoke(
        self,
        window: &WebviewWindow,
        service: &Backend,
        method: &str,
        payload: &Value,
    ) -> Result<Value, String> {
        service.call(json!({"kind":"dialog","method":method,"payload":payload}))?;
        let (send, receive) = mpsc::sync_channel(1);
        let parent = window.clone();
        window
            .run_on_main_thread(move || {
                let result = parent
                    .hwnd()
                    .map_err(|e| e.to_string())
                    .and_then(|owner| self.choose(owner).map_err(|e| e.to_string()));
                let _ = send.send(result);
            })
            .map_err(|e| e.to_string())?;
        let Some(path) = receive.recv().map_err(|e| e.to_string())?? else {
            return Ok(Value::Null);
        };
        service.call(json!({"kind":"dialog","method":method,"payload":payload,"selected":path}))
    }
}
