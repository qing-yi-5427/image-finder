use serde::Deserialize;
use serde_json::{json, value::RawValue, Value};
use std::alloc::{GlobalAlloc, Layout, System};
use std::hint::black_box;
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering::Relaxed};
use std::time::Instant;

struct Counting;
static TRACK: AtomicBool = AtomicBool::new(false);
static BYTES: AtomicUsize = AtomicUsize::new(0);
static CALLS: AtomicUsize = AtomicUsize::new(0);

fn count(size: usize) {
    if TRACK.load(Relaxed) {
        CALLS.fetch_add(1, Relaxed);
        BYTES.fetch_add(size, Relaxed);
    }
}
unsafe impl GlobalAlloc for Counting {
    unsafe fn alloc(&self, l: Layout) -> *mut u8 {
        count(l.size());
        System.alloc(l)
    }
    unsafe fn alloc_zeroed(&self, l: Layout) -> *mut u8 {
        count(l.size());
        System.alloc_zeroed(l)
    }
    unsafe fn realloc(&self, p: *mut u8, l: Layout, n: usize) -> *mut u8 {
        count(n);
        System.realloc(p, l, n)
    }
    unsafe fn dealloc(&self, p: *mut u8, l: Layout) {
        System.dealloc(p, l)
    }
}
#[global_allocator]
static ALLOC: Counting = Counting;

#[derive(Deserialize)]
struct ServiceReply {
    id: Option<u64>,
    result: Option<Box<RawValue>>,
    error: Option<String>,
}

// This definition is copied from the candidate desktop.rs by measure.py.
include!(concat!(env!("CARGO_MANIFEST_DIR"), "/tick.rs"));

fn event(raw: &str, candidate: bool) -> String {
    if candidate {
        let tick: TaskTick = serde_json::from_str(raw).unwrap();
        black_box((&tick.power, tick.can_pause.as_bool(), tick.failure.as_str()));
        String::from(Box::<str>::from(tick.progress))
    } else {
        let tick: Value = serde_json::from_str(raw).unwrap();
        black_box((
            &tick["power"],
            tick["canPause"].as_bool(),
            tick["failure"].as_str(),
        ));
        serde_json::to_string(&tick["progress"]).unwrap()
    }
}
fn reply_event(input: &str, candidate: bool) -> String {
    let reply: ServiceReply = serde_json::from_str(input).unwrap();
    black_box(reply.id.unwrap());
    assert!(reply.error.is_none());
    event(reply.result.as_ref().unwrap().get(), candidate)
}
fn measure(input: &str, raw: &str, full: bool, candidate: bool, iters: u32) -> Value {
    let run = || {
        if full {
            reply_event(black_box(input), candidate)
        } else {
            event(black_box(raw), candidate)
        }
    };
    BYTES.store(0, Relaxed);
    CALLS.store(0, Relaxed);
    TRACK.store(true, Relaxed);
    black_box(run());
    TRACK.store(false, Relaxed);
    let bytes = BYTES.load(Relaxed);
    let allocations = CALLS.load(Relaxed);
    // Allocation accounting is switched off during timed loops.
    let t = Instant::now();
    for _ in 0..iters {
        black_box(run());
    }
    json!({"nanos":t.elapsed().as_nanos() as u64/iters as u64,"allocations":allocations,"allocation_bytes":bytes})
}
fn main() {
    let mut args = std::env::args().skip(1);
    let input = std::fs::read_to_string(args.next().unwrap()).unwrap();
    let iters: u32 = args.next().unwrap().parse().unwrap();
    let folder = std::path::PathBuf::from(args.next().unwrap());
    let raw = serde_json::from_str::<ServiceReply>(&input)
        .unwrap()
        .result
        .unwrap();
    for candidate in [false, true] {
        let name = if candidate { "candidate" } else { "base" };
        std::fs::write(folder.join(name), reply_event(&input, candidate)).unwrap();
    }
    let (mut full, mut inside) = (Vec::new(), Vec::new());
    for round in 0..7 {
        for (outer, dst) in [(false, &mut inside), (true, &mut full)] {
            let mut both = [Value::Null, Value::Null];
            for candidate in if round % 2 == 0 {
                [false, true]
            } else {
                [true, false]
            } {
                both[candidate as usize] = measure(&input, raw.get(), outer, candidate, iters);
            }
            if round > 0 {
                dst.push(both)
            }
        }
    }
    println!(
        "{}",
        json!({"envelope_bytes":input.trim_end().len(),"raw_result_bytes":raw.get().len(),
                         "event_bytes":event(raw.get(),true).len(),"iterations":iters,"including_envelope":full,"event_preparation":inside})
    );
}
