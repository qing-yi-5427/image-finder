use serde_json::{json, Value};
use std::collections::HashMap;
use std::io::{BufRead, BufReader, Write};
use std::os::windows::process::CommandExt;
use std::path::Path;
use std::process::{Child, ChildStdin, Command, Stdio};
use std::sync::{
    atomic::{AtomicU64, Ordering},
    mpsc, Arc, Mutex,
};
use std::time::{Duration, Instant};

type Reply = Result<Value, String>;
type Waiters = Arc<Mutex<HashMap<u64, mpsc::Sender<Reply>>>>;
pub struct Backend {
    input: Mutex<Option<ChildStdin>>,
    child: Mutex<Child>,
    waiters: Waiters,
    next: AtomicU64,
}
impl Backend {
    pub fn start(runtime: &Path, data: &Path) -> std::io::Result<Self> {
        let mut child = Command::new(runtime.join("node.exe"))
            .arg(runtime.join("sidecar.mjs"))
            .arg(format!("--profile={}", data.join("profile").display()))
            .arg(format!("--catalog={}", data.join("catalog").display()))
            .arg("--start-paused")
            .env("IMAGE_FINDER_AI_HOME", data.join("ai"))
            .env("IMAGE_FINDER_AI_SCRIPTS", runtime.join("ai-runtime"))
            .env("IMAGE_FINDER_AI_BOOTSTRAP_DISABLED", "1")
            .current_dir(data)
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::inherit())
            .creation_flags(0x08000000)
            .spawn()?;
        let input = child.stdin.take().expect("piped stdin");
        let output = child.stdout.take().expect("piped stdout");
        let waiters: Waiters = Arc::new(Mutex::new(HashMap::new()));
        let pending = Arc::clone(&waiters);
        std::thread::spawn(move || {
            for line in BufReader::new(output).lines().map_while(Result::ok) {
                let Ok(reply) = serde_json::from_str::<Value>(&line) else {
                    break;
                };
                let Some(id) = reply.get("id").and_then(Value::as_u64) else {
                    continue;
                };
                if let Some(sender) = pending.lock().unwrap().remove(&id) {
                    let result = match reply["error"].as_str() {
                        Some(error) => Err(error.to_owned()),
                        None => Ok(reply["result"].clone()),
                    };
                    let _ = sender.send(result);
                }
            }
            for (_, sender) in pending.lock().unwrap().drain() {
                let _ = sender.send(Err("Service exited".into()));
            }
        });
        Ok(Self {
            input: Mutex::new(Some(input)),
            child: Mutex::new(child),
            waiters,
            next: AtomicU64::new(1),
        })
    }
    pub fn call(&self, mut request: Value) -> Reply {
        let id = self.next.fetch_add(1, Ordering::Relaxed);
        request["id"] = json!(id);
        let bytes = serde_json::to_vec(&request).map_err(|e| e.to_string())?;
        let (send, receive) = mpsc::channel();
        self.waiters.lock().unwrap().insert(id, send);
        let sent = {
            let mut input = self.input.lock().unwrap();
            input.as_mut().is_some_and(|stream| {
                stream
                    .write_all(&bytes)
                    .and_then(|_| stream.write_all(b"\n"))
                    .is_ok()
            })
        };
        if !sent {
            self.waiters.lock().unwrap().remove(&id);
            return Err("Service unavailable".into());
        }
        match receive.recv_timeout(Duration::from_secs(300)) {
            Ok(reply) => reply,
            Err(_) => {
                self.waiters.lock().unwrap().remove(&id);
                Err("Service timed out".into())
            }
        }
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
