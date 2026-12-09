//! A private WebView2 profile with browser-wide proxy settings scoped to this child.
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::io::{self, BufRead, Write};
use std::path::{Path, PathBuf};
use std::sync::{
    atomic::{AtomicU32, Ordering},
    Arc,
};
use tauri::{webview::NewWindowResponse, AppHandle, Manager, WebviewUrl, WebviewWindowBuilder};
use webview2_com::{
    Microsoft::Web::WebView2::Win32::COREWEBVIEW2_PERMISSION_STATE_DENY,
    PermissionRequestedEventHandler,
};

fn login(app: &AppHandle, profile: &Path, flags: &str) -> Result<Value, String> {
    if let Some(login) = app.get_webview_window("pixiv-login") {
        login.set_focus().map_err(|e| e.to_string())?;
        return Ok(json!({"opened":true}));
    }
    let login = WebviewWindowBuilder::new(
        app,
        "pixiv-login",
        WebviewUrl::External("about:blank".parse().unwrap()),
    )
    .title("连接 Pixiv")
    .inner_size(900., 760.)
    .data_directory(profile.into())
    .additional_browser_args(flags)
    .visible(false)
    .focused(false)
    .disable_drag_drop_handler()
    .on_navigation(|url| {
        url.as_str() == "about:blank"
            || (url.scheme() == "https"
                && matches!(
                    url.host_str(),
                    Some("accounts.pixiv.net" | "www.pixiv.net" | "pixiv.net")
                )
                && url.username().is_empty()
                && url.password().is_none()
                && url.port().is_none())
    })
    .on_download(|_, _| false)
    .on_new_window(|_, _| NewWindowResponse::Deny)
    .build()
    .map_err(|e| e.to_string())?;
    let (send, receive) = std::sync::mpsc::channel();
    let init = login
        .with_webview(move |webview| unsafe {
            let result = webview.controller().CoreWebView2().and_then(|core| {
                let mut token = 0;
                core.add_PermissionRequested(
                    &PermissionRequestedEventHandler::create(Box::new(|_, args| {
                        if let Some(args) = args {
                            args.SetState(COREWEBVIEW2_PERMISSION_STATE_DENY)?;
                        }
                        Ok(())
                    })),
                    &mut token,
                )
            });
            let _ = send.send(result.is_ok());
        })
        .is_ok()
        && receive
            .recv_timeout(std::time::Duration::from_secs(4))
            .unwrap_or(false);
    if !init {
        let _ = login.destroy();
        return Err("Cannot initialize Pixiv login window".into());
    }
    let opened = login
        .navigate("https://accounts.pixiv.net/login".parse().unwrap())
        .and_then(|_| login.show())
        .and_then(|_| login.set_focus());
    if let Err(e) = opened {
        let _ = login.destroy();
        return Err(e.to_string());
    }
    Ok(json!({"opened":true}))
}

pub fn run() -> i32 {
    let mut arguments = std::env::args_os().skip(2);
    let (Some(profile), Some(mode), Some(rule), None) = (
        arguments.next(),
        arguments.next(),
        arguments.next(),
        arguments.next(),
    ) else {
        return 2;
    };
    let profile = PathBuf::from(profile);
    if !profile.is_absolute() {
        return 2;
    }
    let rule = rule.to_string_lossy();
    let flags = match (mode.to_str(), rule.as_ref()) {
        (Some("system"), "") => String::new(),
        (Some("direct"), "") => " --no-proxy-server".into(),
        (Some("custom"), address)
            if !address.is_empty()
                && address
                    .bytes()
                    .all(|b| b.is_ascii_alphanumeric() || b".-:/".contains(&b)) =>
        {
            format!(" --proxy-server={address}")
        }
        _ => return 2,
    };
    let flags =
        format!("--disable-background-networking --disable-component-update --no-first-run{flags}");
    let browser_id = Arc::new(AtomicU32::new(0));
    let capture_id = Arc::clone(&browser_id);
    let builder = tauri::Builder::default().setup(move |app| {
        let window = WebviewWindowBuilder::new(
            app,
            "pixiv-session",
            WebviewUrl::External("about:blank".parse()?),
        )
        .title("Pixiv")
        .visible(false)
        .focused(false)
        .skip_taskbar(true)
        .data_directory(profile.clone())
        .additional_browser_args(&flags)
        .on_navigation(|url| url.as_str() == "about:blank")
        .on_new_window(|_, _| NewWindowResponse::Deny)
        .build()?;
        window.with_webview(move |webview| unsafe {
            if let Ok(core) = webview.controller().CoreWebView2() {
                let mut pid = 0;
                if core.BrowserProcessId(&mut pid).is_ok() {
                    capture_id.store(pid, Ordering::Relaxed);
                }
            }
        })?;
        let app = app.handle().clone();
        let shutdown = app.clone();
        let (commands, input) = std::sync::mpsc::sync_channel(1);
        std::thread::spawn(move || {
            for line in io::stdin().lock().lines().map_while(Result::ok) {
                if line == "close" {
                    shutdown.exit(0);
                    break;
                }
                if commands.send(line).is_err() { break; }
            }
        });
        std::thread::spawn(move || {
            let url: tauri::Url = "https://www.pixiv.net/"
                .parse()
                .expect("fixed Pixiv origin");
            for line in input {
                let reply: Result<Value,String> = if line == "status" {
                    match window.cookies_for_url(url.clone()) {
                        Ok(cookies) => {
                            let mut session: Vec<_> = cookies.iter().filter(|c| c.name() == "PHPSESSID").collect();
                            session.sort_unstable_by_key(|cookie| cookie.value());
                            let values: Vec<_> = session.iter().map(|c| c.value()).collect();
                            let fingerprint = (!session.is_empty()).then(|| format!("{:x}", Sha256::digest(values.join("\0").as_bytes())));
                            let expires = session.iter().filter_map(|c| c.expires_datetime()).min().map(|d| d.unix_timestamp());
                            Ok(json!({"sessionPresent": !session.is_empty(), "fingerprint": fingerprint,
                                "sessionOnly": session.iter().any(|c| c.expires_datetime().is_none()), "expiresAt": expires,
                                "loginWindowOpen": app.get_webview_window("pixiv-login").is_some(),
                                "browserPid": browser_id.load(Ordering::Relaxed)}))
                        },
                        Err(_) => Err("Cannot read Pixiv profile".into()),
                    }
                } else if line == "connect" {
                    login(&app, &profile, &flags)
                } else if line == "logout" {
                    let close = app.get_webview_window("pixiv-login").map(|w| w.destroy()).transpose();
                    close.and_then(|_| window.clear_all_browsing_data()).map(|_|json!({"cleared":true})).map_err(|e|e.to_string())
                } else if let Some(address) = line.strip_prefix("get ") {
                    crate::pixiv_response::get(&app, &profile, &flags, address)
                } else {
                    Err("Unknown source request".into())
                };
                let reply = reply.unwrap_or_else(|error| json!({"error": error}));
                let mut output = io::stdout().lock();
                if writeln!(output, "{reply}")
                    .and_then(|_| output.flush())
                    .is_err()
                {
                    break;
                }
            }
            app.exit(0);
        });
        Ok(())
    });
    let Ok(app) = builder.build(crate::app_context()) else {
        return 3;
    };
    app.run_return(|_, _| {})
}
