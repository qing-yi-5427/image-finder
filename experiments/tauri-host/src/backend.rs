use crate::image_stream::MediaEndpoint;
use serde::Deserialize;
use serde_json::value::RawValue;
use serde_json::{json, Value};
use std::collections::HashMap;
use std::io::{BufRead, BufReader, BufWriter, Write};
use std::os::windows::io::AsRawHandle;
use std::os::windows::process::CommandExt;
use std::path::Path;
use std::process::{Child, ChildStdin, Command, Stdio};
use std::sync::{
    atomic::{AtomicU64, Ordering},
    Arc, Mutex, OnceLock,
};
use std::time::{Duration, Instant};
use tokio::sync::{mpsc, oneshot};
use windows_sys::Win32::{Foundation::WAIT_OBJECT_0, System::Threading::WaitForSingleObject};

type Reply = Result<Value, String>;
type RawReply = Result<Box<RawValue>, String>;
type Waiters = Arc<Mutex<Option<HashMap<u64, oneshot::Sender<RawReply>>>>>;

#[derive(Deserialize)]
struct ServiceReply {
    id: Option<u64>,
    result: Option<Box<RawValue>>,
    error: Option<String>,
}

// Reuse storage for ordinary gallery pages. Release an unusually large
// allocation before blocking for another reply, without limiting reply size.
fn read_service_line(reader: &mut impl BufRead, line: &mut String) -> std::io::Result<bool> {
    if line.capacity() > 256 * 1024 {
        *line = String::new();
    } else {
        line.clear();
    }
    if reader.read_line(line)? == 0 {
        return Ok(false);
    }
    // Match BufRead::lines for both the handshake and subsequent messages.
    if line.ends_with('\n') {
        line.pop();
        if line.ends_with('\r') {
            line.pop();
        }
    }
    Ok(true)
}

// Also remove the slot when WebView shutdown cancels a waiting task.
struct Pending<'a> {
    id: u64,
    waiters: Option<&'a Waiters>,
}
impl Drop for Pending<'_> {
    fn drop(&mut self) {
        if let Some(waiters) = self.waiters {
            if let Some(pending) = waiters.lock().unwrap().as_mut() {
                pending.remove(&self.id);
            }
        }
    }
}

fn request_timeout(request: &Value) -> Duration {
    // A confirmed folder selection runs cache.configure or ai.configureHome in
    // the sidecar. Initial cache.initialize is local to the sidecar at startup.
    if request["kind"] == "dialog"
        && request["selected"].is_string()
        && matches!(
            request["method"].as_str(),
            Some("cache.select" | "ai.environmentSelect")
        )
    {
        Duration::from_secs(30 * 60)
    } else {
        Duration::from_secs(5 * 60)
    }
}

#[cfg(test)]
#[test]
fn confirmed_storage_moves_get_the_electron_timeout() {
    let ordinary = Duration::from_secs(300);
    for method in ["cache.select", "ai.environmentSelect"] {
        let mut dialog = json!({"kind":"dialog","method":method,"payload":{}});
        assert_eq!(request_timeout(&dialog), ordinary);
        dialog["selected"] = json!("C:/fixture");
        assert_eq!(request_timeout(&dialog), Duration::from_secs(1800));
        assert_eq!(
            request_timeout(&json!({"method":method,"payload":{}})),
            ordinary
        );
    }
    assert_eq!(
        request_timeout(
            &json!({"kind":"dialog","method":"system.restore","selected":"C:/fixture"})
        ),
        ordinary
    );
    assert_eq!(
        request_timeout(&json!({"kind":"desktop","method":"tick"})),
        ordinary
    );
}

fn write_requests(input: ChildStdin, mut queue: mpsc::Receiver<Vec<u8>>) -> std::io::Result<()> {
    let mut pipe = BufWriter::new(input);
    while let Some(first) = queue.blocking_recv() {
        pipe.write_all(&first)?;
        // Flush immediately unless another complete request is already waiting.
        for _ in 0..15 {
            let Ok(next) = queue.try_recv() else {
                break;
            };
            pipe.write_all(&next)?;
        }
        pipe.flush()?;
    }
    Ok(())
}

pub struct Backend {
    media: OnceLock<std::io::Result<MediaEndpoint>>,
    announcement: Mutex<std::sync::mpsc::Receiver<std::io::Result<MediaEndpoint>>>,
    deadline: Instant,
    input: Mutex<Option<mpsc::Sender<Vec<u8>>>>,
    child: Mutex<Child>,
    waiters: Waiters,
    next: AtomicU64,
}
impl Backend {
    pub fn start(
        runtime: &Path,
        data: &Path,
        profile: &Path,
        catalog: &Path,
    ) -> std::io::Result<Self> {
        let mut child = Command::new(runtime.join("node.exe"))
            .arg(runtime.join("sidecar.mjs"))
            .arg(format!("--profile={}", profile.display()))
            .arg(format!("--catalog={}", catalog.display()))
            .args(
                std::env::args_os()
                    .skip(1)
                    .any(|arg| arg == "--start-paused")
                    .then_some("--start-paused"),
            )
            .arg("--serve-images")
            .env("IMAGE_FINDER_PIXIV_HOST", std::env::current_exe()?)
            .env("IMAGE_FINDER_AI_SCRIPTS", runtime.join("ai-runtime"))
            .current_dir(data)
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::inherit())
            .creation_flags(0x08000000)
            .spawn()?;
        let input = child.stdin.take().expect("piped stdin");
        let output = child.stdout.take().expect("piped stdout");
        let waiters: Waiters = Arc::new(Mutex::new(Some(HashMap::new())));
        let (sender, queue) = mpsc::channel(32);
        let writing = Arc::clone(&waiters);
        std::thread::spawn(move || {
            if write_requests(input, queue).is_err() {
                writing.lock().unwrap().take();
            }
        });
        let pending = Arc::clone(&waiters);
        let (announce, announcement) = std::sync::mpsc::sync_channel(1);
        let deadline = Instant::now() + Duration::from_secs(15);
        std::thread::spawn(move || {
            let mut reader = BufReader::new(output);
            let mut line = String::new();
            let handshake = read_service_line(&mut reader, &mut line).and_then(|present| {
                // Browser startup might consume an already queued reply after
                // the deadline. Only a reply received in time is valid.
                if Instant::now() > deadline {
                    return Err(std::io::ErrorKind::TimedOut.into());
                }
                if !present {
                    return Err(std::io::Error::new(
                        std::io::ErrorKind::UnexpectedEof,
                        "Catalog process exited before image initialization",
                    ));
                }
                MediaEndpoint::handshake(&line)
            });
            let valid = handshake.is_ok();
            if announce.send(handshake).is_err() || !valid {
                pending.lock().unwrap().take();
                return;
            }
            while let Ok(true) = read_service_line(&mut reader, &mut line) {
                let Ok(reply) = serde_json::from_str::<ServiceReply>(&line) else {
                    break;
                };
                let Some(id) = reply.id else {
                    continue;
                };
                let sender = pending
                    .lock()
                    .unwrap()
                    .as_mut()
                    .and_then(|map| map.remove(&id));
                if let Some(sender) = sender {
                    let result = match reply.error {
                        Some(error) => Err(error),
                        None => Ok(reply.result.unwrap_or_else(|| RawValue::NULL.to_owned())),
                    };
                    let _ = sender.send(result);
                }
            }
            pending.lock().unwrap().take();
        });
        Ok(Self {
            media: OnceLock::new(),
            announcement: Mutex::new(announcement),
            deadline,
            input: Mutex::new(Some(sender)),
            child: Mutex::new(child),
            waiters,
            next: AtomicU64::new(1),
        })
    }
    // The browser and the catalog can start together. The first HTML request and
    // setup must agree on one validated endpoint, including a failed handshake.
    pub fn media(&self) -> std::io::Result<&MediaEndpoint> {
        self.media
            .get_or_init(|| {
                self.announcement
                    .lock()
                    .unwrap()
                    .recv_timeout(self.deadline.saturating_duration_since(Instant::now()))
                    .map_err(|e| std::io::Error::new(std::io::ErrorKind::TimedOut, e))?
            })
            .as_ref()
            .map_err(|e| std::io::Error::new(e.kind(), e.to_string()))
    }
    pub fn call(&self, request: Value) -> Reply {
        tauri::async_runtime::block_on(self.call_async(request))
    }

    pub async fn call_async(&self, request: Value) -> Reply {
        let raw = self.call_raw_async(request).await?;
        serde_json::from_str(raw.get()).map_err(|e| e.to_string())
    }

    // Renderer-bound results can travel as validated JSON, including large gallery pages.
    pub async fn call_raw_async(&self, mut request: Value) -> RawReply {
        let sender = self
            .input
            .lock()
            .unwrap()
            .clone()
            .ok_or("Service unavailable")?;
        let id = self.next.fetch_add(1, Ordering::Relaxed);
        request["id"] = json!(id);
        tokio::time::timeout(request_timeout(&request), async {
            let slot = sender.reserve().await.map_err(|_| "Service unavailable")?;
            let mut bytes = serde_json::to_vec(&request).map_err(|e| e.to_string())?;
            bytes.push(b'\n');
            let (send, receive) = oneshot::channel();
            self.waiters
                .lock()
                .unwrap()
                .as_mut()
                .ok_or("Service exited")?
                .insert(id, send);
            let mut pending = Pending {
                id,
                waiters: Some(&self.waiters),
            };
            slot.send(bytes);
            // Closing the host drops its last sender once submissions are queued;
            // the writer can deliver EOF while replies are still draining.
            drop(sender);
            let reply = receive.await;
            // The reader removed this entry before completing the channel.
            pending.waiters = None;
            reply.map_err(|_| "Service exited")?
        })
        .await
        .map_err(|_| "Service timed out")?
    }
    pub fn stop(&self) {
        self.input.lock().unwrap().take();
        let mut child = self.child.lock().unwrap();
        // Long-running catalog operations get the same shutdown budget as
        // Electron's ServiceHost. The sidecar cancels work as soon as it gets EOF.
        // Child owns a valid process handle until this guard is dropped.
        // A failed startup has no accepted work. Preserve the separate 15 s
        // handshake deadline instead of adding the normal shutdown timeout.
        if self.media().is_err()
            || unsafe { WaitForSingleObject(child.as_raw_handle(), 40_000) } != WAIT_OBJECT_0
        {
            let _ = child.kill();
        }
        let _ = child.wait();
    }
}
