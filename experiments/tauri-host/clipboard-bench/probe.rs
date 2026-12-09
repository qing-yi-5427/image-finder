#![allow(dead_code)]
mod base {
    include!(env!("CLIPBOARD_BASE"));
    pub fn probe(
        source: &serde_json::Value,
        timing: crate::Timing,
    ) -> Result<serde_json::Value, String> {
        let png = read_png(source).ok_or("无法接收剪贴板图片，请重试。")?;
        let bitmap = Memory::new(&dib(&png)?).map_err(|e| e.to_string())?;
        let original = Memory::new(&png).map_err(|e| e.to_string())?;
        // Baseline Windows global blocks have no logical-length field.
        let png_len = png.len();
        drop(png);
        unsafe {
            let bh = GlobalLock(bitmap.0).cast::<u8>();
            let ph = GlobalLock(original.0).cast::<u8>();
            assert!(!bh.is_null() && !ph.is_null());
            let head = std::slice::from_raw_parts(bh, 124);
            let size = u32::from_le_bytes(head[20..24].try_into().unwrap()) as usize;
            assert!(windows::Win32::System::Memory::GlobalSize(bitmap.0) >= size + 124);
            assert!(windows::Win32::System::Memory::GlobalSize(original.0) >= png_len);
            let result = timing.finish(
                std::slice::from_raw_parts(bh, size + 124),
                std::slice::from_raw_parts(ph, png_len),
            );
            let _ = GlobalUnlock(original.0);
            let _ = GlobalUnlock(bitmap.0);
            Ok(result)
        }
    }
}
mod candidate {
    include!(env!("CLIPBOARD_CANDIDATE"));
    pub fn probe(
        source: &serde_json::Value,
        timing: crate::Timing,
    ) -> Result<serde_json::Value, String> {
        let (mut bitmap, mut original) = prepare_image(source)?;
        let bh = bitmap.lock().map_err(|e| e.to_string())?;
        let ph = original.lock().map_err(|e| e.to_string())?;
        Ok(timing.finish(&bh, &ph))
    }
}
use sha2::{Digest, Sha256};
use std::time::Instant;
use windows::Win32::{
    Foundation::FILETIME,
    System::{
        ProcessStatus::{GetProcessMemoryInfo, PROCESS_MEMORY_COUNTERS},
        Threading::{GetCurrentProcess, GetProcessTimes},
    },
};

fn cpu() -> f64 {
    let (mut start, mut exit, mut kernel, mut user) = (
        FILETIME::default(),
        FILETIME::default(),
        FILETIME::default(),
        FILETIME::default(),
    );
    unsafe {
        GetProcessTimes(
            GetCurrentProcess(),
            &mut start,
            &mut exit,
            &mut kernel,
            &mut user,
        )
        .unwrap();
    }
    let ticks = |v: FILETIME| ((v.dwHighDateTime as u64) << 32) | (v.dwLowDateTime as u64);
    (ticks(kernel) + ticks(user)) as f64 / 10000.0
}
fn peak() -> usize {
    let mut counters = PROCESS_MEMORY_COUNTERS::default();
    let size = std::mem::size_of_val(&counters) as u32;
    unsafe {
        GetProcessMemoryInfo(GetCurrentProcess(), &mut counters, size).unwrap();
    }
    counters.PeakPagefileUsage
}
struct Timing {
    start: Instant,
    cpu_start: f64,
}
impl Timing {
    fn finish(self, bmp: &[u8], png: &[u8]) -> serde_json::Value {
        let prepare_ms = self.start.elapsed().as_secs_f64() * 1000.0;
        let cpu_prepare = cpu() - self.cpu_start;
        let peak_private_bytes = peak();
        let check = Instant::now();
        let bytes_png = format!("{:x}", Sha256::digest(png));
        let bytes_dib = format!("{:x}", Sha256::digest(bmp));
        serde_json::json!({"png_sha256": bytes_png, "dib_sha256": bytes_dib, "png_bytes":png.len(), "dib_bytes":bmp.len(),
           "prepare_ms":prepare_ms, "prepare_cpu_ms":cpu_prepare, "peak_private_bytes":peak_private_bytes, "hash_ms":check.elapsed().as_secs_f64()*1000.0,
           "hash_cpu_ms":cpu()-self.cpu_start-cpu_prepare})
    }
}
fn main() -> Result<(), String> {
    let mut args = std::env::args().skip(1);
    let mode = args.next().ok_or("mode required")?;
    let source = serde_json::from_str(&args.next().ok_or("descriptor required")?)
        .map_err(|e| e.to_string())?;
    let timing = Timing {
        start: Instant::now(),
        cpu_start: cpu(),
    };
    let result = match mode.as_str() {
        "base" => base::probe(&source, timing),
        "candidate" => candidate::probe(&source, timing),
        _ => return Err("unknown mode".into()),
    }?;
    println!("{}", result);
    Ok(())
}
