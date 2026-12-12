use serde::Deserialize;
use serde_json::{json, value::RawValue, Value};
use std::alloc::{GlobalAlloc, Layout, System};
use std::hint::black_box;
use std::io::{self, BufRead, BufReader, Cursor, Write};
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering::Relaxed};
use std::time::Instant;

include!("reply.rs");

const RETAIN_MAX: usize = 256 * 1024;

struct Count;
static ON: AtomicBool = AtomicBool::new(false);
static CALLS: AtomicU64 = AtomicU64::new(0);
static BYTES: AtomicU64 = AtomicU64::new(0);
fn account(n: usize) {
    if ON.load(Relaxed) {
        CALLS.fetch_add(1, Relaxed);
        BYTES.fetch_add(n as u64, Relaxed);
    }
}
unsafe impl GlobalAlloc for Count {
    unsafe fn alloc(&self, l: Layout) -> *mut u8 {
        account(l.size());
        System.alloc(l)
    }
    unsafe fn alloc_zeroed(&self, l: Layout) -> *mut u8 {
        account(l.size());
        System.alloc_zeroed(l)
    }
    unsafe fn realloc(&self, p: *mut u8, l: Layout, n: usize) -> *mut u8 {
        account(n);
        System.realloc(p, l, n)
    }
    unsafe fn dealloc(&self, p: *mut u8, l: Layout) {
        System.dealloc(p, l)
    }
}
#[global_allocator]
static HEAP: Count = Count;
fn allocated<T>(f: impl FnOnce() -> T) -> (T, Value) {
    CALLS.store(0, Relaxed);
    BYTES.store(0, Relaxed);
    ON.store(true, Relaxed);
    let outcome = black_box(f());
    ON.store(false, Relaxed);
    let metrics = json!({"calls":CALLS.load(Relaxed),"bytes":BYTES.load(Relaxed)});
    (outcome, metrics)
}

#[link(name = "kernel32")]
extern "system" {
    fn QueryThreadCycleTime(thread: isize, count: *mut u64) -> i32;
    fn GetCurrentThread() -> isize;
}
fn cycles() -> u64 {
    let mut value = 0;
    assert_ne!(
        unsafe { QueryThreadCycleTime(GetCurrentThread(), &mut value) },
        0
    );
    value
}

fn consume(line: &str) -> usize {
    let reply: ServiceReply = serde_json::from_str(black_box(line)).unwrap();
    let result = if let Some(error) = reply.error {
        Err(error)
    } else {
        Ok(reply.result.unwrap_or_else(|| RawValue::NULL.to_owned()))
    };
    black_box(reply.id);
    let data = black_box(result).unwrap();
    let size = data.get().len();
    black_box(String::from(Box::<str>::from(data)));
    size
}
fn run<R: BufRead>(mut source: R, reuse: bool, count: usize) -> (usize, usize) {
    let mut total = 0;
    let mut n = 0;
    if reuse {
        let mut buffer = String::new();
        while n < count && read_service_line(&mut source, &mut buffer).unwrap() {
            total += consume(&buffer);
            n += 1;
        }
    } else {
        let mut lines = source.lines();
        while n < count {
            let line = lines.next().unwrap().unwrap();
            total += consume(&line);
            n += 1;
        }
    }
    assert_eq!(n, count);
    (total, n)
}
fn verify() {
    let mut normal = vec![
        b"".to_vec(),
        b"abc".to_vec(),
        b"a\r".to_vec(),
        b"a\r\nb\n\nc\r\r\n".to_vec(),
        b"xyz\n\xff\nabc".to_vec(),
        b"before\n\xfe".to_vec(),
        b"a\0b\n\t".to_vec(),
        "春天🌱\r\n🍔\n".as_bytes().to_vec(),
    ];
    for key in ["detail", "page120", "page500", "extra", "mixed"] {
        normal.push(std::fs::read(format!("{key}.jsonl")).unwrap());
    }
    for (case, bytes) in normal.iter().enumerate() {
        for size in [1, 17, 4096, 8192] {
            if bytes.len() > 10000 && size == 1 {
                continue;
            }
            let mut fresh = BufReader::with_capacity(size, Cursor::new(bytes)).lines();
            let mut reused = BufReader::with_capacity(size, Cursor::new(bytes));
            let mut line = String::new();
            loop {
                let a = fresh.next().transpose();
                let b = read_service_line(&mut reused, &mut line);
                match (a, b) {
                    (Ok(Some(actual)), Ok(true)) => assert_eq!(line, actual),
                    (Ok(None), Ok(false)) => break,
                    (Err(a), Err(b)) => {
                        assert_eq!(a.kind(), b.kind());
                        break;
                    }
                    other => panic!("mismatch {case} {other:?}"),
                }
            }
        }
    }
    let mut huge = std::fs::read("extra.jsonl").unwrap();
    huge.extend_from_slice(b"{\"id\":99,\"result\":null}\n");
    let mut read = BufReader::new(Cursor::new(huge));
    let mut buffer = String::new();
    assert!(read_service_line(&mut read, &mut buffer).unwrap());
    let max = buffer.capacity();
    assert!(max > RETAIN_MAX);
    assert!(read_service_line(&mut read, &mut buffer).unwrap());
    let small = buffer.capacity();
    assert!(small < 512);
    assert_eq!(consume(&buffer), 4);
    println!(
        "{}",
        json!({"verified_line_cases":normal.len(),"huge_capacity":max,"next_capacity":small})
    );
}
fn request_counts(native: bool) {
    for n in [1, 120, 500, 2000] {
        let ids: Vec<_> = (0..n)
            .map(|i| format!("00000000-0000-4000-b000-{i:012}"))
            .collect();
        let raw = if native {
            json!({"fileIds":ids})
        } else {
            json!({"fileIds":ids,"rating":4})
        };
        let len = serde_json::to_string(&raw).unwrap().len();
        assert!(len <= 100_000);
        let mut observations = vec![];
        for candidate in [false, true] {
            let value = raw.clone();
            let method = if native {
                "files.drag"
            } else {
                "organization.apply"
            }
            .to_string();
            let (mut envelope, stats) = allocated(move || {
                if candidate {
                    let mut message = if native {
                        json!({"kind":"fileAction","method":method})
                    } else {
                        json!({"method":method})
                    };
                    message["payload"] = value;
                    message
                } else if native {
                    json!({"kind":"fileAction","method":method,"payload":value})
                } else {
                    json!({"method":method,"payload":value})
                }
            });
            envelope["id"] = json!(73);
            let bytes = serde_json::to_vec(&envelope).unwrap();
            observations.push((stats, bytes));
        }
        assert_eq!(observations[0].1, observations[1].1);
        println!(
            "{}",
            json!({"method":if native {"files.drag"} else {"organization.apply"},"ids":n,"payloadBytes":len,"before":observations[0].0,"after":observations[1].0,"identical":true})
        );
    }
}
fn reader_counts() {
    for key in ["detail", "page120", "page500", "extra", "mixed"] {
        let input = std::fs::read(format!("{key}.jsonl")).unwrap();
        let bytes = input.repeat(16);
        let n = bytes.iter().filter(|&&b| b == b'\n').count();
        let mut data = vec![];
        for reuse in [false, true] {
            let source = BufReader::new(Cursor::new(&bytes));
            let (counts, alloc) = allocated(|| run(source, reuse, n));
            data.push((counts, alloc));
        }
        assert_eq!(data[0].0, data[1].0);
        println!(
            "{}",
            json!({"case":key,"count":n,"resultBytes":data[0].0.0,"before":data[0].1,"after":data[1].1})
        );
    }
}
fn timed(reuse: bool, bytes: &[u8], rounds: usize, use_pipe: bool) -> (u64, u64, usize) {
    let count = bytes.iter().filter(|&&b| b == b'\n').count() * rounds;
    let measure = |source: &mut dyn BufRead| {
        let start = Instant::now();
        let cycle0 = cycles();
        let (length, _) = run(source, reuse, count);
        (start.elapsed().as_nanos() as u64, cycles() - cycle0, length)
    };
    if use_pipe {
        let (read, mut write) = io::pipe().unwrap();
        std::thread::scope(|scope| {
            let worker = scope.spawn(move || {
                for _ in 0..rounds {
                    write.write_all(bytes).unwrap();
                }
            });
            let mut reader = BufReader::new(read);
            let result = measure(&mut reader);
            worker.join().unwrap();
            result
        })
    } else {
        let data = bytes.repeat(rounds);
        let mut reader = BufReader::new(Cursor::new(&data));
        measure(&mut reader)
    }
}
fn timings() {
    for key in ["detail", "page120", "page500", "extra", "mixed"] {
        let bytes = std::fs::read(format!("{key}.jsonl")).unwrap();
        let per = bytes.iter().filter(|&&b| b == b'\n').count();
        for pipe in [false, true] {
            let rounds = if pipe {
                (4_000_000 / bytes.len()).clamp(8, 900)
            } else {
                (8_000_000 / bytes.len()).clamp(10, 5000)
            };
            for i in 0..9 {
                let mut rows = [(0, 0, 0); 2];
                for reuse in if i % 2 == 0 {
                    [true, false]
                } else {
                    [false, true]
                } {
                    rows[reuse as usize] = timed(reuse, &bytes, rounds, pipe);
                }
                assert_eq!(rows[0].2, rows[1].2);
                if i != 0 {
                    println!(
                        "{}",
                        json!({"case":key,"pipe":pipe,"pair":i,"count":rounds*per,"before":rows[0],"after":rows[1]})
                    );
                }
            }
        }
    }
}
fn main() {
    match std::env::args().nth(1).as_deref() {
        Some("time") => timings(),
        _ => {
            verify();
            reader_counts();
            request_counts(false);
            request_counts(true);
        }
    }
}
