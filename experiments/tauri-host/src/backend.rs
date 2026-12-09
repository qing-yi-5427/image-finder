use crate::image_stream::MediaEndpoint;
use serde_json::{json, Value};
use std::collections::HashMap;
use std::io::{BufRead, BufReader, BufWriter, Write};
use std::os::windows::process::CommandExt;
use std::path::Path;
use std::process::{Child, ChildStdin, Command, Stdio};
use std::sync::{
    atomic::{AtomicU64, Ordering},
    Arc, Mutex,
};
use std::time::{Duration, Instant};
use tokio::sync::{mpsc, oneshot};

type Reply = Result<Value, String>;
type Waiters = Arc<Mutex<Option<HashMap<u64, oneshot::Sender<Reply>>>>>;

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
    pub media: MediaEndpoint,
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
        std::thread::spawn(move || {
            let mut lines = BufReader::new(output).lines();
            let handshake = lines
                .next()
                .transpose()
                .and_then(|line| {
                    line.ok_or_else(|| {
                        std::io::Error::new(
                            std::io::ErrorKind::UnexpectedEof,
                            "Catalog process exited before image initialization",
                        )
                    })
                })
                .and_then(|line| MediaEndpoint::handshake(&line));
            let valid = handshake.is_ok();
            if announce.send(handshake).is_err() || !valid {
                pending.lock().unwrap().take();
                return;
            }
            for line in lines.map_while(Result::ok) {
                let Ok(mut reply) = serde_json::from_str::<Value>(&line) else {
                    break;
                };
                let Some(id) = reply.get("id").and_then(Value::as_u64) else {
                    continue;
                };
                let sender = pending
                    .lock()
                    .unwrap()
                    .as_mut()
                    .and_then(|map| map.remove(&id));
                if let Some(sender) = sender {
                    let result = match reply["error"].as_str() {
                        Some(error) => Err(error.to_owned()),
                        None => Ok(reply["result"].take()),
                    };
                    let _ = sender.send(result);
                }
            }
            pending.lock().unwrap().take();
        });
        let media = announcement
            .recv_timeout(Duration::from_secs(15))
            .map_err(|e| std::io::Error::new(std::io::ErrorKind::TimedOut, e))
            .and_then(|reply| reply);
        let media = match media {
            Ok(media) => media,
            Err(error) => {
                drop(sender);
                let _ = child.kill();
                let _ = child.wait();
                return Err(error);
            }
        };
        Ok(Self {
            media,
            input: Mutex::new(Some(sender)),
            child: Mutex::new(child),
            waiters,
            next: AtomicU64::new(1),
        })
    }
    pub fn call(&self, request: Value) -> Reply {
        tauri::async_runtime::block_on(self.call_async(request))
    }

    pub async fn call_async(&self, mut request: Value) -> Reply {
        let sender = self
            .input
            .lock()
            .unwrap()
            .clone()
            .ok_or("Service unavailable")?;
        let id = self.next.fetch_add(1, Ordering::Relaxed);
        request["id"] = json!(id);
        tokio::time::timeout(Duration::from_secs(300), async {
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
        let deadline = Instant::now() + Duration::from_secs(5);
        while Instant::now() < deadline {
            if child.try_wait().ok().flatten().is_some() {
                return;
            }
            std::thread::sleep(Duration::from_millis(30));
        }
        let _ = child.kill();
        let _ = child.wait();
    }
}
