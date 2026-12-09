use crate::backend::Backend;
use crate::native_files::Apartment;
use serde_json::{json, Value};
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

    fn choose(self, owner: Option<HWND>) -> WinResult<Option<String>> {
        // dispatch gives each pending picker its own blocking worker. Keeping
        // the Shell's modal loop off the WebView thread lets other requests finish.
        let _apartment = Apartment::enter()?;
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
            if let Err(error) = dialog.Show(owner) {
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

    fn pick(self, window: &WebviewWindow) -> Result<Option<String>, String> {
        let owner = match self {
            Self::CacheFolder | Self::AiFolder => Some(window.hwnd().map_err(|e| e.to_string())?),
            _ => None,
        };
        self.choose(owner).map_err(|e| e.to_string())
    }

    pub fn invoke(
        self,
        window: &WebviewWindow,
        service: &Backend,
        method: &str,
        payload: &Value,
    ) -> Result<Value, String> {
        let mut request = json!({"kind":"dialog","method":method,"payload":payload});
        let token = service.call(request.clone())?;
        let ai_folder = matches!(self, Self::AiFolder);
        if ai_folder {
            request["selectionToken"] = token;
        }
        match self.pick(window) {
            Ok(Some(path)) => request["selected"] = Value::String(path),
            Ok(None) if !ai_folder => return Ok(Value::Null),
            Ok(None) => request["selected"] = Value::Null,
            Err(error) => {
                if ai_folder {
                    request["selected"] = Value::Null;
                    service.call(request)?;
                }
                return Err(error);
            }
        }
        service.call(request)
    }
}
