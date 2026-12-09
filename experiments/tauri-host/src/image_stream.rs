use serde_json::Value;
use std::{borrow::Cow, io};
use tauri::http::{Request, Response};

#[derive(Clone)]
pub struct MediaEndpoint {
    origin: String,
    base: String,
}

impl MediaEndpoint {
    pub fn handshake(line: &str) -> io::Result<Self> {
        fn invalid() -> io::Error {
            io::Error::new(io::ErrorKind::InvalidData, "Invalid local image endpoint")
        }
        let reply: Value = serde_json::from_str(line).map_err(|_| invalid())?;
        let origin = reply["origin"].as_str().ok_or_else(invalid)?;
        let port = origin
            .strip_prefix("http://127.0.0.1:")
            .ok_or_else(invalid)?;
        let port: u16 = port.parse().map_err(|_| invalid())?;
        let base = reply["base"].as_str().ok_or_else(invalid)?;
        let token = base
            .strip_prefix(origin)
            .and_then(|v| v.strip_prefix('/'))
            .and_then(|v| v.strip_suffix("/image/"))
            .ok_or_else(invalid)?;
        if reply["event"] != "media-ready"
            || port == 0
            || origin != format!("http://127.0.0.1:{port}")
            || token.len() != 64
            || !token.bytes().all(|b| b.is_ascii_hexdigit())
        {
            return Err(invalid());
        }
        Ok(Self {
            origin: origin.into(),
            base: base.into(),
        })
    }

    pub fn bootstrap(&self) -> String {
        format!(
            r#"if (window === window.top && location.origin === "http://tauri.localhost") {{
          Object.defineProperty(window, "imageFinderMediaBase", {{value: {}}});
        }}"#,
            serde_json::to_string(&self.base).unwrap()
        )
    }

    pub fn restrict_images(
        &self,
        request: Request<Vec<u8>>,
        response: &mut Response<Cow<'static, [u8]>>,
    ) {
        if !matches!(request.uri().path(), "/" | "/index.html") {
            return;
        }
        if let Ok(html) = std::str::from_utf8(response.body()) {
            if html.contains("http://ifimage.localhost") {
                let updated = html.replace("http://ifimage.localhost", &self.origin);
                *response.body_mut() = Cow::Owned(updated.into_bytes());
                response.headers_mut().remove("Content-Length");
                response.headers_mut().remove("ETag");
                response
                    .headers_mut()
                    .insert("Cache-Control", "no-store".parse().unwrap());
            }
        }
    }
}
