//! Read the HTTP response in the same WebView2 profile as the sign-in window.
use serde_json::{json, Value};
use std::path::Path;
use std::sync::{
    atomic::{AtomicU64, Ordering},
    mpsc,
};
use std::time::Duration;
use tauri::{webview::NewWindowResponse, AppHandle, WebviewUrl, WebviewWindowBuilder};
use webview2_com::Microsoft::Web::WebView2::Win32::*;
use webview2_com::{
    take_pwstr, NavigationCompletedEventHandler, NavigationStartingEventHandler,
    WebResourceResponseReceivedEventHandler, WebResourceResponseViewGetContentCompletedHandler,
};
use windows::core::{w, Interface, HSTRING, PCWSTR, PWSTR};
use windows::Win32::System::Com::IStream;

const AUTH: &str = "https://www.pixiv.net/ajax/user/self";
static NEXT: AtomicU64 = AtomicU64::new(0);

fn allowed(url: &tauri::Url) -> bool {
    if url.as_str() == AUTH {
        return true;
    }
    url.scheme() == "https"
        && url.host_str() == Some("www.pixiv.net")
        && url.port().is_none()
        && url.username().is_empty()
        && url.password().is_none()
        && url.fragment().is_none()
        && url.query_pairs().all(|(k, _)| k == "lang")
        && url.path().strip_prefix("/ajax/illust/").is_some_and(|id| {
            (5..=12).contains(&id.len())
                && !id.starts_with('0')
                && id.bytes().all(|b| b.is_ascii_digit())
        })
}

fn header(headers: &ICoreWebView2HttpResponseHeaders, key: PCWSTR) -> Option<String> {
    let mut value = PWSTR::null();
    unsafe { headers.GetHeader(key, &mut value).ok()? };
    Some(take_pwstr(value))
}

fn redirect_result(auth: bool, location: &str) -> Result<Value, &'static str> {
    if !auth {
        return Err("Official source redirected");
    }
    Ok(json!({"status":302,"headers":{"location":location},"body":""}))
}

fn body(stream: Option<IStream>, max: usize) -> Result<String, &'static str> {
    let Some(stream) = stream else {
        return Ok(String::new());
    };
    let mut bytes = Vec::new();
    let mut block = [0u8; 16384];
    loop {
        let mut read = 0;
        unsafe {
            stream
                .Read(
                    block.as_mut_ptr().cast(),
                    block.len() as u32,
                    Some(&mut read),
                )
                .ok()
        }
        .map_err(|_| "Source body unavailable")?;
        if read == 0 {
            break;
        }
        if bytes.len() + read as usize > max {
            return Err("Source response too large");
        }
        bytes.extend_from_slice(&block[..read as usize]);
    }
    Ok(String::from_utf8_lossy(&bytes).into_owned())
}

pub fn get(app: &AppHandle, profile: &Path, flags: &str, address: &str) -> Result<Value, String> {
    let url = tauri::Url::parse(address).map_err(|_| "Source URL denied")?;
    if !allowed(&url) {
        return Err("Source URL denied".into());
    }
    let target = url.to_string();
    let allow = target.clone();
    let auth = target == AUTH;
    let max = if auth { 65536 } else { 4_000_000 };
    let (send, receive) = mpsc::channel();
    let blocked = send.clone();
    let window = WebviewWindowBuilder::new(
        app,
        format!("pixiv-request-{}", NEXT.fetch_add(1, Ordering::Relaxed)),
        WebviewUrl::External("about:blank".parse().unwrap()),
    )
    .visible(false)
    .focused(false)
    .skip_taskbar(true)
    .data_directory(profile.to_owned())
    .additional_browser_args(flags)
    .on_download(|_, _| false)
    .on_new_window(|_, _| NewWindowResponse::Deny)
    .on_navigation(move |u| {
        if u.as_str() == "about:blank" || u.as_str() == allow {
            return true;
        }
        // The window has no script, user interaction or secondary navigation.
        // Some runtimes report the redirect here before the response callback.
        if matches!(u.scheme(), "http" | "https") {
            let _ = blocked.send(redirect_result(auth, u.as_str()));
        }
        false
    })
    .build()
    .map_err(|_| "Cannot create Pixiv request")?;
    let setup = window.with_webview(move |webview| unsafe {
        let init = || -> windows::core::Result<()> {
            let core = webview.controller().CoreWebView2()?;
            core.Settings()?.SetIsScriptEnabled(false)?;
            core.Settings()?.SetAreDefaultScriptDialogsEnabled(false)?;
            let core2: ICoreWebView2_2 = core.cast()?;
            let env: ICoreWebView2Environment2 = webview.environment().cast()?;
            let response = send.clone();
            let wanted = target.clone();
            let mut token = 0;
            let redirected = send.clone();
            core.add_NavigationStarting(&NavigationStartingEventHandler::create(Box::new(move |_, args| {
                if let Some(args) = args {
                    let mut redirect = windows::core::BOOL::default();
                    args.IsRedirected(&mut redirect)?;
                    if redirect.as_bool() {
                        let mut destination = PWSTR::null();
                        args.Uri(&mut destination)?;
                        let location = take_pwstr(destination);
                        args.SetCancel(true)?;
                        // WebView2 may suppress the response event for redirects.
                        // The verifier only consumes the redirect class and target.
                        let _ = redirected.send(redirect_result(auth, &location));
                    }
                }
                Ok(())
            })), &mut token)?;
            let failed = send.clone();
            core.add_NavigationCompleted(&NavigationCompletedEventHandler::create(Box::new(move |_, args| {
                if let Some(args) = args {
                    let mut success = windows::core::BOOL::default();
                    args.IsSuccess(&mut success)?;
                    if !success.as_bool() {
                        let mut error = COREWEBVIEW2_WEB_ERROR_STATUS_UNKNOWN;
                        let mut http = 0;
                        args.WebErrorStatus(&mut error)?;
                        args.cast::<ICoreWebView2NavigationCompletedEventArgs2>()?.HttpStatusCode(&mut http)?;
                        if http == 0 && error != COREWEBVIEW2_WEB_ERROR_STATUS_OPERATION_CANCELED {
                            let _ = failed.send(Err("Official source network unavailable"));
                        }
                    }
                }
                Ok(())
            })), &mut token)?;
            core2.add_WebResourceResponseReceived(&WebResourceResponseReceivedEventHandler::create(Box::new(move |_, event| {
                let Some(event) = event else { return Ok(()) };
                let mut uri = PWSTR::null();
                event.Request()?.Uri(&mut uri)?;
                if take_pwstr(uri) != wanted { return Ok(()); }
                let view = event.Response()?;
                let mut status = 0;
                view.StatusCode(&mut status)?;
                let headers = view.Headers()?;
                let mut fields = serde_json::Map::new();
                for (name, key) in [("location", w!("Location")), ("content-type", w!("Content-Type")), ("retry-after", w!("Retry-After"))] {
                    if let Some(value) = header(&headers, key) { fields.insert(name.into(), Value::String(value)); }
                }
                if (300..400).contains(&status) {
                    let _ = response.send(if auth { Ok(json!({"status":status,"headers":fields,"body":""})) }
                        else { Err("Official source redirected") });
                    return Ok(());
                }
                if header(&headers, w!("Content-Length")).and_then(|x| x.parse::<usize>().ok()).is_some_and(|n| n > max) {
                    let _ = response.send(Err("Source response too large"));
                    return Ok(());
                }
                let reply = response.clone();
                let got = view.GetContent(&WebResourceResponseViewGetContentCompletedHandler::create(Box::new(move |hr, stream| {
                    let result = hr.map_err(|_| "Cannot read source response").and_then(|_| body(stream, max))
                        .map(|text| json!({"status":status,"headers":fields,"body":text}));
                    let _ = reply.send(result);
                    Ok(())
                })));
                if got.is_err() { let _ = response.send(Err("Source body unavailable")); }
                Ok(())
            })), &mut token)?;
            let request = env.CreateWebResourceRequest(&HSTRING::from(target.as_str()), w!("GET"), None,
                w!("Accept: application/json\r\nCache-Control: no-cache\r\nReferer: https://www.pixiv.net/"))?;
            core2.NavigateWithWebResourceRequest(&request)
        };
        if init().is_err() { let _ = send.send(Err("Cannot start Pixiv request")); }
    });
    let result = setup
        .map_err(|_| "Cannot start Pixiv request")
        .and_then(|_| {
            receive
                .recv_timeout(Duration::from_secs(if auth { 14 } else { 29 }))
                .unwrap_or(Err("Official source request timed out"))
        });
    let _ = window.destroy();
    result.map_err(String::from)
}
