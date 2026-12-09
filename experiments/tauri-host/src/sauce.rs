use crate::backend::Backend;
use serde_json::{json, Value};
use std::fs;
use std::io::{self, Read, Write};
use std::os::windows::process::CommandExt;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::ptr;
use std::sync::Mutex;
use windows_sys::Win32::Foundation::LocalFree;
use windows_sys::Win32::Security::Cryptography::{
    CryptProtectData, CryptUnprotectData, CRYPTPROTECT_UI_FORBIDDEN, CRYPT_INTEGER_BLOB,
};

const INVALID: &str = "Malformed invocation payload";
const NO_KEY: &str = "请先配置 SauceNAO API Key";
const STORE_ERROR: &str = "无法读取或更新 SauceNAO 的系统加密密钥";
const FILENAME: &str = "saucenao-key.dpapi";
const MAX_PREVIEW: usize = 1024 * 1024;

fn valid_key(bytes: &[u8]) -> bool {
    (16..=128).contains(&bytes.len())
        && bytes
            .iter()
            .all(|b| b.is_ascii_alphanumeric() || *b == b'_' || *b == b'-')
}

fn protect(bytes: &[u8], encrypt: bool) -> Result<Vec<u8>, &'static str> {
    let input = CRYPT_INTEGER_BLOB {
        cbData: bytes.len() as u32,
        pbData: bytes.as_ptr().cast_mut(),
    };
    let mut output = CRYPT_INTEGER_BLOB::default();
    unsafe {
        let ok = if encrypt {
            CryptProtectData(
                &input,
                ptr::null(),
                ptr::null(),
                ptr::null(),
                ptr::null(),
                CRYPTPROTECT_UI_FORBIDDEN,
                &mut output,
            )
        } else {
            CryptUnprotectData(
                &input,
                ptr::null_mut(),
                ptr::null(),
                ptr::null(),
                ptr::null(),
                CRYPTPROTECT_UI_FORBIDDEN,
                &mut output,
            )
        };
        if ok == 0 {
            return Err(STORE_ERROR);
        }
        let data = std::slice::from_raw_parts_mut(output.pbData, output.cbData as usize);
        let result = data.to_vec();
        data.fill(0);
        LocalFree(output.pbData.cast());
        Ok(result)
    }
}

fn load_key(catalog: &Path) -> Option<Vec<u8>> {
    let file = fs::File::open(catalog.join(FILENAME)).ok()?;
    let mut cipher = Vec::new();
    file.take(4097).read_to_end(&mut cipher).ok()?;
    if cipher.is_empty() || cipher.len() > 4096 {
        return None;
    }
    protect(&cipher, false).ok().filter(|key| valid_key(key))
}

pub struct SauceStore {
    catalog: PathBuf,
    configured: Mutex<bool>,
}

impl SauceStore {
    pub fn new(catalog: PathBuf) -> Self {
        let configured = Mutex::new(load_key(&catalog).is_some());
        Self {
            catalog,
            configured,
        }
    }

    pub fn invoke(
        &self,
        service: &Backend,
        method: &str,
        payload: &Value,
    ) -> Result<Value, String> {
        let fields = payload.as_object().ok_or(INVALID)?;
        if method == "sauce.configure" {
            let key = fields
                .get("apiKey")
                .and_then(Value::as_str)
                .ok_or(INVALID)?;
            if fields.len() != 1 || !(key.is_empty() || valid_key(key.as_bytes())) {
                return Err(INVALID.into());
            }
            let mut configured = self.configured.lock().map_err(|_| STORE_ERROR)?;
            let dest = self.catalog.join(FILENAME);
            if key.is_empty() {
                match fs::remove_file(&dest) {
                    Err(e) if e.kind() != io::ErrorKind::NotFound => return Err(STORE_ERROR.into()),
                    _ => (),
                }
            } else {
                let cipher = protect(key.as_bytes(), true)?;
                let tmp = self
                    .catalog
                    .join(format!("{FILENAME}.{}.tmp", std::process::id()));
                if let Err(e) = fs::write(&tmp, cipher).and_then(|_| fs::rename(&tmp, &dest)) {
                    let _ = fs::remove_file(&tmp);
                    return Err(format!("{STORE_ERROR} ({:?})", e.kind()));
                }
            }
            *configured = !key.is_empty();
            // The catalog only receives its notification with an empty key.
            service.call(json!({"kind":"sauce","method":method,"payload":{"apiKey":""}}))?;
            return Ok(json!({"configured":*configured}));
        }
        if !fields.is_empty() {
            return Err(INVALID.into());
        }
        let configured = *self.configured.lock().map_err(|_| STORE_ERROR)?;
        if method == "sauce.resume" && !configured {
            return Err(NO_KEY.into());
        }
        let mut result = service.call(json!({"kind":"sauce","method":method,"payload":{}}))?;
        if method == "sauce.status" {
            result["configured"] = json!(configured);
        }
        Ok(result)
    }
}

// The catalog sends only its downscaled JPEG. The API key travels to the
// fixed-endpoint submitter through a separate anonymous pipe, never through
// the catalog connection, command line, environment or application logs.
pub fn submit() -> Result<(), &'static str> {
    let mut args = std::env::args_os().skip(2);
    let (Some(catalog), None) = (args.next(), args.next()) else {
        return Err("Invalid transport configuration");
    };
    let executable = std::env::current_exe().map_err(|_| "Invalid transport paths")?;
    let runtime = executable
        .parent()
        .ok_or("Invalid transport paths")?
        .join("backend");
    if !Path::new(&catalog).is_absolute() {
        return Err("Invalid transport paths");
    }
    let mut preview = Vec::new();
    io::stdin()
        .lock()
        .take((MAX_PREVIEW + 1) as u64)
        .read_to_end(&mut preview)
        .map_err(|_| "SAUCE_INVALID_PREVIEW")?;
    if !(10..=MAX_PREVIEW).contains(&preview.len()) {
        return Err("SAUCE_INVALID_PREVIEW");
    }
    let mut key = load_key(Path::new(&catalog)).ok_or("SAUCE_NOT_CONFIGURED")?;
    let mut child = Command::new(runtime.join("node.exe"))
        .arg(runtime.join("sauce-submit.mjs"))
        .arg("--submit")
        .current_dir(&runtime)
        .env_remove("NODE_OPTIONS")
        .env_remove("NODE_PATH")
        .creation_flags(0x08000000)
        .stdin(Stdio::piped())
        .stdout(Stdio::inherit())
        .stderr(Stdio::null())
        .spawn()
        .map_err(|_| "SAUCE_TRANSPORT_UNAVAILABLE")?;
    let mut input = child.stdin.take().expect("piped stdin");
    let sent = input.write_all(&key).and_then(|_| input.write_all(b"\n"));
    key.fill(0);
    let sent = sent.and_then(|_| input.write_all(&preview));
    drop(input);
    let status = child.wait().map_err(|_| "SAUCE_TRANSPORT_UNAVAILABLE")?;
    if sent.is_err() || !status.success() {
        return Err("SAUCE_TRANSPORT_UNAVAILABLE");
    }
    Ok(())
}
