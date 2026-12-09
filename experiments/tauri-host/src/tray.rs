use crate::{backend::Backend, desktop::Desktop};
use serde_json::json;
use std::sync::{Arc, Mutex};
use tauri::{
    menu::{Menu, MenuEvent, MenuItem, PredefinedMenuItem},
    tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent},
    App, AppHandle, Emitter, EventTarget, Manager, WebviewWindow, Wry,
};
use windows_sys::Win32::UI::WindowsAndMessaging::{MessageBoxW, MB_ICONERROR, MB_OK};

pub const ID: &str = "image-finder";

struct Items {
    power: MenuItem<Wry>,
    pause: MenuItem<Wry>,
    displayed: Mutex<(bool, bool)>,
}

pub fn update(window: &WebviewWindow, enabled: bool, can_pause: Option<bool>) {
    let app = window.app_handle().clone();
    {
        let Some(items) = app.try_state::<Items>() else {
            return;
        };
        let previous = items.displayed.lock().unwrap();
        if previous.0 == enabled && can_pause.is_none_or(|pause| previous.1 == pause) {
            return;
        }
    }
    let _ = window.run_on_main_thread(move || {
        let Some(items) = app.try_state::<Items>() else {
            return;
        };
        let mut previous = items.displayed.lock().unwrap();
        if previous.0 != enabled {
            let label = if enabled {
                "关闭任务防休眠"
            } else {
                "开启任务防休眠"
            };
            if items.power.set_text(label).is_ok() {
                previous.0 = enabled;
            }
        }
        if let Some(pause) = can_pause {
            if previous.1 != pause && items.pause.set_enabled(pause).is_ok() {
                previous.1 = pause;
            }
        }
    });
}

fn show(window: &WebviewWindow) {
    if window.is_minimized().unwrap_or(false) {
        let _ = window.unminimize();
    }
    let _ = window.show();
    let _ = window.set_focus();
}

fn report(window: &WebviewWindow, message: String) {
    let owner = window.clone();
    let _ = window.run_on_main_thread(move || {
        show(&owner);
        if let Ok(hwnd) = owner.hwnd() {
            let title: Vec<u16> = "托盘操作失败\0".encode_utf16().collect();
            let detail: Vec<u16> = message.encode_utf16().chain([0]).collect();
            unsafe {
                MessageBoxW(
                    hwnd.0,
                    detail.as_ptr(),
                    title.as_ptr(),
                    MB_OK | MB_ICONERROR,
                )
            };
        }
    });
}

fn menu_action(app: &AppHandle, event: MenuEvent) {
    let Some(window) = app.get_webview_window("main") else {
        return;
    };
    let id = event.id.as_ref();
    match id {
        "tray.show" => show(&window),
        "tray.tasks" | "tray.settings" => {
            show(&window);
            let page = if id == "tray.tasks" {
                "tasks"
            } else {
                "settings"
            };
            let _ = window.emit_to(
                EventTarget::webview_window("main"),
                "image-finder-app-event",
                json!({"type":"navigate","page":page}),
            );
        }
        "tray.power" | "tray.pause" => {
            let toggle_power = id == "tray.power";
            let service = Arc::clone(app.state::<Arc<Backend>>().inner());
            let desktop = Arc::clone(app.state::<Arc<Desktop>>().inner());
            tauri::async_runtime::spawn_blocking(move || {
                let result = if toggle_power {
                    desktop
                        .power(&window, &service, "power.get", json!({}))
                        .and_then(|current| {
                            desktop
                                .power(
                                    &window,
                                    &service,
                                    "power.set",
                                    json!({"enabled":current["enabled"] != true}),
                                )
                                .map(|_| ())
                        })
                } else {
                    service
                        .call(json!({"kind":"desktop","method":"tray.pause"}))
                        .and_then(|reply| desktop.apply_tick(&window, &reply))
                };
                if let Err(error) = result {
                    report(&window, error);
                }
            });
        }
        "tray.quit" => app.exit(0),
        _ => {}
    }
}

pub fn install(app: &App) -> tauri::Result<()> {
    let item = |id, title, enabled| MenuItem::with_id(app, id, title, enabled, None::<&str>);
    let restore = item("tray.show", "显示主窗口", true)?;
    let tasks = item("tray.tasks", "后台任务", true)?;
    let settings = item("tray.settings", "设置", true)?;
    let power = item("tray.power", "开启任务防休眠", true)?;
    let pause = item("tray.pause", "暂停正在运行的任务", false)?;
    let quit = item("tray.quit", "退出", true)?;
    let separator = PredefinedMenuItem::separator(app)?;
    let footer = PredefinedMenuItem::separator(app)?;
    let menu = Menu::with_items(
        app,
        &[
            &restore, &tasks, &settings, &separator, &power, &pause, &footer, &quit,
        ],
    )?;
    let icon = app
        .default_window_icon()
        .expect("Packaged application icon missing");
    TrayIconBuilder::with_id(ID)
        .icon(icon.clone())
        .tooltip("Image Finder")
        .menu(&menu)
        .show_menu_on_left_click(false)
        .on_menu_event(menu_action)
        .on_tray_icon_event(|tray, event| {
            if matches!(
                event,
                TrayIconEvent::Click {
                    button: MouseButton::Left,
                    button_state: MouseButtonState::Up,
                    ..
                } | TrayIconEvent::DoubleClick {
                    button: MouseButton::Left,
                    ..
                }
            ) {
                if let Some(window) = tray.app_handle().get_webview_window("main") {
                    show(&window);
                }
            }
        })
        .build(app)?;
    app.manage(Items {
        power,
        pause,
        displayed: Mutex::new((false, false)),
    });
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::mpsc;
    use std::time::{Duration, Instant};
    use windows_sys::Win32::UI::WindowsAndMessaging::GetForegroundWindow;

    // This opt-in test needs Explorer's notification area on the input desktop.
    // It creates neither a WebView nor a visible application window.
    #[test]
    #[ignore = "briefly registers an icon with the interactive Explorer shell"]
    fn explorer_registers_product_icon() {
        let before = unsafe { GetForegroundWindow() };
        let (send, receive) = mpsc::sync_channel(1);
        let app = tauri::Builder::default()
            .any_thread()
            .setup(move |app| {
                install(app)?;
                let handle = app.handle().clone();
                std::thread::spawn(move || {
                    let result = (|| -> Result<_, String> {
                        let items = handle.state::<Items>();
                        if items.power.text().map_err(|e| e.to_string())? != "开启任务防休眠"
                            || items.pause.is_enabled().map_err(|e| e.to_string())?
                        {
                            return Err("Wrong initial notification menu".into());
                        }
                        let icon = handle.tray_by_id(ID).ok_or("Missing notification icon")?;
                        let deadline = Instant::now() + Duration::from_secs(1);
                        loop {
                            if let Some(rect) = icon.rect().map_err(|e| e.to_string())? {
                                let size = rect.size.to_physical::<u32>(1.0);
                                if size.width > 0 && size.height > 0 {
                                    return Ok((size.width, size.height));
                                }
                            }
                            if Instant::now() >= deadline {
                                return Err("Explorer returned no icon rectangle".into());
                            }
                            std::thread::sleep(Duration::from_millis(25));
                        }
                    })();
                    drop(handle.remove_tray_by_id(ID));
                    let _ = send.send((result, handle.tray_by_id(ID).is_none()));
                    handle.exit(0);
                });
                Ok(())
            })
            .build(tauri::generate_context!())
            .unwrap();
        assert_eq!(app.run_return(|_, _| {}), 0);
        let (size, removed) = receive.recv_timeout(Duration::from_secs(2)).unwrap();
        let size = size.unwrap();
        assert!(removed);
        assert_eq!(unsafe { GetForegroundWindow() }, before);
        println!(
            "Explorer icon rectangle {}x{}, removed, foreground preserved",
            size.0, size.1
        );
    }
}
