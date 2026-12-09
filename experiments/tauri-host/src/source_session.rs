//! A private WebView2 profile with browser-wide proxy settings scoped to this child.
use serde_json::json;
use std::io::{self, BufRead, Write};
use std::path::PathBuf;
use std::sync::{
    atomic::{AtomicU32, Ordering},
    Arc,
};
use tauri::{webview::NewWindowResponse, WebviewUrl, WebviewWindowBuilder};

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
        .data_directory(profile)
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
        std::thread::spawn(move || {
            let url: tauri::Url = "https://www.pixiv.net/"
                .parse()
                .expect("fixed Pixiv origin");
            for line in io::stdin().lock().lines().map_while(Result::ok) {
                let reply = if line == "status" {
                    match window.cookies_for_url(url.clone()) {
                        Ok(cookies) => json!({
                            "sessionPresent": cookies.iter().any(|c| c.name() == "PHPSESSID"),
                            "loginWindowOpen": window.is_visible().unwrap_or(false),
                            "browserPid": browser_id.load(Ordering::Relaxed),
                        }),
                        Err(_) => json!({"error":"Cannot read Pixiv profile"}),
                    }
                } else {
                    json!({"error":"Unknown source request"})
                };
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
