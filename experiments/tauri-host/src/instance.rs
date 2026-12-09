use sha2::{Digest, Sha256};
use std::{
    ffi::c_void,
    io,
    os::windows::{
        ffi::OsStrExt,
        io::{AsRawHandle, FromRawHandle, OwnedHandle},
    },
    path::Path,
    sync::{Arc, Mutex},
};
use tauri::WebviewWindow;
use windows_sys::Win32::{
    Foundation::{GetLastError, ERROR_ALREADY_EXISTS, HWND, INVALID_HANDLE_VALUE},
    System::Threading::{
        CreateEventW, RegisterWaitForSingleObject, SetEvent, UnregisterWaitEx, INFINITE,
        WT_EXECUTEDEFAULT,
    },
    UI::WindowsAndMessaging::{
        AllowSetForegroundWindow, EnumWindows, GetPropW, GetWindowThreadProcessId, RemovePropW,
        SetPropW,
    },
};

// The event is created before SQLite or WebView2. An early second launch
// leaves it signaled until the UI registers its wait. A kernel handle also
// disappears on process failure without leaving a stale PID file.
pub struct Instance {
    // Cancel the callback before closing the event it observes.
    registration: Mutex<Option<Registration>>,
    event: OwnedHandle,
    name: Vec<u16>,
}

struct Registration {
    wait: usize,
    hwnd: usize,
    property: Vec<u16>,
    _window: Box<WebviewWindow>,
}
impl Drop for Registration {
    fn drop(&mut self) {
        unsafe {
            UnregisterWaitEx(self.wait as _, INVALID_HANDLE_VALUE);
            RemovePropW(self.hwnd as _, self.property.as_ptr());
        }
    }
}

unsafe extern "system" fn grant_foreground(hwnd: HWND, name: isize) -> i32 {
    if unsafe { GetPropW(hwnd, name as *const u16) }.is_null() {
        return 1;
    }
    let mut pid = 0;
    unsafe {
        GetWindowThreadProcessId(hwnd, &mut pid);
        AllowSetForegroundWindow(pid);
    }
    0
}

unsafe extern "system" fn activate(context: *mut c_void, _: bool) {
    let window = unsafe { &*context.cast::<WebviewWindow>() };
    let owner = window.clone();
    let _ = window.run_on_main_thread(move || {
        if owner.is_minimized().unwrap_or(false) {
            let _ = owner.unminimize();
        }
        let _ = owner.show();
        let _ = owner.set_focus();
    });
}

fn event_name(directory: &Path) -> io::Result<Vec<u16>> {
    let path = std::fs::canonicalize(directory)?;
    let mut digest = Sha256::new();
    // Preserve unpaired UTF-16 units instead of turning distinct names into U+FFFD.
    for unit in char::decode_utf16(path.as_os_str().encode_wide()) {
        match unit {
            Ok(c) => {
                for letter in c.to_lowercase() {
                    for code in letter.encode_utf16(&mut [0; 2]) {
                        digest.update(code.to_le_bytes());
                    }
                }
            }
            Err(error) => digest.update(error.unpaired_surrogate().to_le_bytes()),
        }
    }
    Ok(
        format!("Global\\ImageFinder.Directory.{:x}", digest.finalize())
            .encode_utf16()
            .chain(Some(0))
            .collect(),
    )
}

fn claim(name: Vec<u16>) -> io::Result<Option<Instance>> {
    unsafe {
        let raw = CreateEventW(std::ptr::null(), 0, 0, name.as_ptr());
        if raw.is_null() {
            return Err(io::Error::last_os_error());
        }
        let existing = GetLastError() == ERROR_ALREADY_EXISTS;
        let event = OwnedHandle::from_raw_handle(raw);
        if existing {
            // A user-initiated second process can grant Windows foreground
            // activation to the first HWND on its own desktop.
            EnumWindows(Some(grant_foreground), name.as_ptr() as isize);
            if SetEvent(raw) == 0 {
                return Err(io::Error::last_os_error());
            }
            return Ok(None);
        }
        Ok(Some(Instance {
            registration: Mutex::new(None),
            event,
            name,
        }))
    }
}

pub fn acquire(catalog: &Path, profile: &Path) -> io::Result<Option<Arc<Vec<Instance>>>> {
    let mut names = vec![event_name(catalog)?, event_name(profile)?];
    names.sort_unstable();
    names.dedup();
    let mut guards = Vec::new();
    for name in names {
        let Some(guard) = claim(name)? else {
            return Ok(None);
        };
        guards.push(guard);
    }
    Ok(Some(Arc::new(guards)))
}

impl Instance {
    pub fn bind(&self, window: &WebviewWindow) -> io::Result<()> {
        let hwnd = window.hwnd().map_err(io::Error::other)?.0;
        let owner = Box::new(window.clone());
        let context = (&*owner as *const WebviewWindow).cast();
        let mut wait = std::ptr::null_mut();
        unsafe {
            if SetPropW(hwnd, self.name.as_ptr(), 1usize as _) == 0 {
                return Err(io::Error::last_os_error());
            }
            if RegisterWaitForSingleObject(
                &mut wait,
                self.event.as_raw_handle(),
                Some(activate),
                context,
                INFINITE,
                WT_EXECUTEDEFAULT,
            ) == 0
            {
                let failure = io::Error::last_os_error();
                RemovePropW(hwnd, self.name.as_ptr());
                return Err(failure);
            }
        }
        *self.registration.lock().unwrap() = Some(Registration {
            wait: wait as usize,
            hwnd: hwnd as usize,
            property: self.name.clone(),
            _window: owner,
        });
        Ok(())
    }
}
