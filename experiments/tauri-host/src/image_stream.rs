use serde_json::Value;
use std::{borrow::Cow, io};
use tauri::http::Response;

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

    pub fn base(&self) -> &str {
        &self.base
    }

    pub fn restrict_images(&self, response: &mut Response<Cow<'static, [u8]>>) {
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

#[test]
fn page_allows_only_the_announced_origin_without_embedding_the_token() {
    let origin = "http://127.0.0.1:3218";
    let token = "ac".repeat(32);
    let msg = serde_json::json!({"event":"media-ready", "origin":origin, "base":format!("{origin}/{token}/image/")});
    let endpoint = MediaEndpoint::handshake(&msg.to_string()).unwrap();
    assert_eq!(endpoint.base(), msg["base"]);
    let mut page = Response::builder()
        .header("ETag", "old")
        .header("Content-Length", "38")
        .body(Cow::Borrowed(
            b"img-src 'self' http://ifimage.localhost" as &[u8],
        ))
        .unwrap();
    endpoint.restrict_images(&mut page);
    assert_eq!(
        page.body().as_ref(),
        format!("img-src 'self' {origin}").as_bytes()
    );
    assert_eq!(page.headers()["Cache-Control"], "no-store");
    assert!(!page.headers().contains_key("ETag"));
    assert!(!page.headers().contains_key("Content-Length"));
    for invalid in [
        "http://localhost:3218",
        "http://127.0.0.1:0",
        "http://127.0.0.1:03218",
    ] {
        assert!(MediaEndpoint::handshake(&msg.to_string().replace(origin, invalid)).is_err());
    }
    assert!(MediaEndpoint::handshake(&msg.to_string().replace(&token, "short")).is_err());
}
