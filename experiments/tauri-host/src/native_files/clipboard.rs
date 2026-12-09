use std::{io::Cursor, thread, time::Duration};
use windows::{
    core::{w, Result as WinResult},
    Win32::{
        Foundation::{GlobalFree, HANDLE, HGLOBAL, HWND},
        System::{
            DataExchange::{
                CloseClipboard, EmptyClipboard, OpenClipboard, RegisterClipboardFormatW,
                SetClipboardData,
            },
            Memory::{GlobalAlloc, GlobalLock, GlobalUnlock, GMEM_MOVEABLE, GMEM_ZEROINIT},
            Ole::{CF_DIBV5, CF_HDROP, CF_UNICODETEXT},
        },
    },
};

struct Memory {
    handle: HGLOBAL,
    len: usize,
}

struct Locked<'a> {
    block: &'a mut Memory,
    ptr: std::ptr::NonNull<u8>,
}

impl std::ops::Deref for Locked<'_> {
    type Target = [u8];

    fn deref(&self) -> &[u8] {
        // GlobalLock pins the allocation until this guard is dropped.
        unsafe { std::slice::from_raw_parts(self.ptr.as_ptr(), self.block.len) }
    }
}

impl std::ops::DerefMut for Locked<'_> {
    fn deref_mut(&mut self) -> &mut [u8] {
        // The guard holds the exclusive borrow of its zero-initialized block.
        unsafe { std::slice::from_raw_parts_mut(self.ptr.as_ptr(), self.block.len) }
    }
}

impl Drop for Locked<'_> {
    fn drop(&mut self) {
        unsafe {
            let _ = GlobalUnlock(self.block.handle);
        }
    }
}

impl Memory {
    fn allocate(len: usize) -> WinResult<Self> {
        let handle = unsafe { GlobalAlloc(GMEM_MOVEABLE | GMEM_ZEROINIT, len.max(1))? };
        Ok(Self { handle, len })
    }

    fn lock(&mut self) -> WinResult<Locked<'_>> {
        let ptr = unsafe { GlobalLock(self.handle) }.cast::<u8>();
        let ptr = std::ptr::NonNull::new(ptr).ok_or_else(windows::core::Error::from_thread)?;
        Ok(Locked { block: self, ptr })
    }

    fn new(bytes: &[u8]) -> WinResult<Self> {
        let mut block = Self::allocate(bytes.len())?;
        block.lock()?.copy_from_slice(bytes);
        Ok(block)
    }
    fn publish(self, format: u32) -> WinResult<()> {
        unsafe {
            SetClipboardData(format, Some(HANDLE(self.handle.0)))?;
        }
        std::mem::forget(self); // Ownership transfers to Windows only on success.
        Ok(())
    }
}
impl Drop for Memory {
    fn drop(&mut self) {
        unsafe {
            let _ = GlobalFree(Some(self.handle));
        }
    }
}

struct Clipboard;
impl Drop for Clipboard {
    fn drop(&mut self) {
        unsafe {
            let _ = CloseClipboard();
        }
    }
}

fn publish(owner: HWND, items: Vec<(u32, Memory)>) -> Result<(), String> {
    for attempt in 0..8 {
        if unsafe { OpenClipboard(Some(owner)) }.is_ok() {
            let _clipboard = Clipboard;
            unsafe {
                EmptyClipboard().map_err(|e| e.to_string())?;
            }
            for (format, bytes) in items {
                bytes.publish(format).map_err(|e| e.to_string())?;
            }
            return Ok(());
        }
        if attempt < 7 {
            thread::sleep(Duration::from_millis(12));
        }
    }
    Err("文件剪贴板暂不可用，可能被其他程序占用，请重试。".into())
}

fn path_data(paths: &[&str], files: bool) -> (u32, Vec<u8>) {
    let (format, mut data, text) = if files {
        // DROPFILES followed by a double-null-terminated UTF-16 path list.
        let mut header = vec![0u8; 20];
        header[0..4].copy_from_slice(&20u32.to_le_bytes());
        header[16..20].copy_from_slice(&1u32.to_le_bytes());
        (CF_HDROP, header, paths.join("\0") + "\0")
    } else {
        (CF_UNICODETEXT, Vec::new(), paths.join("\r\n"))
    };
    for code in text.encode_utf16().chain(Some(0)) {
        data.extend_from_slice(&code.to_le_bytes());
    }
    (format.0 as u32, data)
}

pub(super) fn write_paths(owner: HWND, paths: &[&str], files: bool) -> Result<(), String> {
    let (format, data) = path_data(paths, files);
    publish(
        owner,
        vec![(format, Memory::new(&data).map_err(|e| e.to_string())?)],
    )
}

fn dib(bytes: &[u8]) -> Result<Memory, String> {
    let mut decoder = png::Decoder::new(Cursor::new(bytes));
    decoder.set_limits(png::Limits {
        bytes: 256 * 1024 * 1024,
    });
    decoder.set_transformations(png::Transformations::normalize_to_color8());
    let mut reader = decoder.read_info().map_err(|e| e.to_string())?;
    let (width, height) = reader.info().size();
    let pixels = u64::from(width) * u64::from(height);
    if pixels > 25_000_000 {
        return Err("复制图片最多支持 2500 万像素。".into());
    }
    let mut bitmap = Memory::allocate(124 + 4 * pixels as usize).map_err(|e| e.to_string())?;
    let mut out = bitmap.lock().map_err(|e| e.to_string())?;
    let destination = &mut out[124..];
    let info = reader.next_frame(destination).map_err(|e| e.to_string())?;
    if info.width != width || info.height != height || info.bit_depth != png::BitDepth::Eight {
        return Err("Invalid clipboard image".into());
    }
    match info.color_type {
        png::ColorType::Rgba => {
            for pixel in destination.chunks_exact_mut(4) {
                pixel.swap(0, 2);
            }
        }
        png::ColorType::Rgb => expand_bgra(destination, |[r, g, b]| [b, g, r, 255]),
        png::ColorType::GrayscaleAlpha => expand_bgra(destination, |[g, a]| [g, g, g, a]),
        png::ColorType::Grayscale => expand_bgra(destination, |[g]| [g, g, g, 255]),
        png::ColorType::Indexed => return Err("Invalid clipboard image".into()),
    }
    // BITMAPV5HEADER with explicit BGRA masks, top-down scanlines and sRGB.
    for (offset, value) in [
        (0, 124u32),
        (4, width),
        (8, (-(height as i32)) as u32),
        (16, 3),
        (20, (4 * pixels) as u32),
        (40, 0x00ff0000),
        (44, 0x0000ff00),
        (48, 0x000000ff),
        (52, 0xff000000),
        (56, 0x73524742),
        (108, 4),
    ] {
        out[offset..offset + 4].copy_from_slice(&value.to_le_bytes());
    }
    out[12..14].copy_from_slice(&1u16.to_le_bytes());
    out[14..16].copy_from_slice(&32u16.to_le_bytes());
    drop(out);
    Ok(bitmap)
}

fn expand_bgra<const N: usize>(buffer: &mut [u8], convert: impl Fn([u8; N]) -> [u8; 4]) {
    // Expanding backwards preserves the smaller packed pixels yet to be read.
    for index in (0..buffer.len() / 4).rev() {
        let pixel = std::array::from_fn(|channel| buffer[index * N + channel]);
        buffer[index * 4..][..4].copy_from_slice(&convert(pixel));
    }
}

fn read_png(argument: &serde_json::Value) -> Option<Memory> {
    use std::io::{Read, Write};
    use std::net::{Ipv4Addr, SocketAddr, TcpStream};
    let token = argument["token"].as_str()?;
    let port = u16::try_from(argument["port"].as_u64()?).ok()?;
    let size = usize::try_from(argument["size"].as_u64()?).ok()?;
    if token.len() != 64
        || !token.bytes().all(|c| c.is_ascii_hexdigit())
        || size > 128 * 1024 * 1024
    {
        return None;
    }
    let mut stream = TcpStream::connect_timeout(
        &SocketAddr::from((Ipv4Addr::LOCALHOST, port)),
        Duration::from_secs(5),
    )
    .ok()?;
    stream
        .set_read_timeout(Some(Duration::from_secs(15)))
        .ok()?;
    stream.write_all(token.as_bytes()).ok()?;
    let mut bytes = Memory::allocate(size).ok()?;
    stream.read_exact(&mut bytes.lock().ok()?).ok()?;
    Some(bytes)
}

fn prepare_image(source: &serde_json::Value) -> Result<(Memory, Memory), String> {
    let mut original = read_png(source).ok_or("无法接收剪贴板图片，请重试。")?;
    let pixels = original.lock().map_err(|e| e.to_string())?;
    let bitmap = dib(&pixels)?;
    drop(pixels);
    Ok((bitmap, original))
}

pub(super) fn write_image(owner: HWND, source: &serde_json::Value) -> Result<(), String> {
    let (bitmap, original) = prepare_image(source)?;
    let format = unsafe { RegisterClipboardFormatW(w!("PNG")) };
    if format == 0 {
        return Err("无法注册 PNG 剪贴板格式。".into());
    }
    publish(owner, vec![(CF_DIBV5.0 as u32, bitmap), (format, original)])
}

#[cfg(test)]
mod tests {
    use super::*;
    use windows::Win32::UI::Shell::{DragQueryFileW, HDROP};

    #[test]
    #[ignore = "requires the private live image stream opened by file-actions-check.mjs"]
    fn received_image() {
        let source = serde_json::from_str(&std::env::var("IF_TEST_NATIVE_PNG").unwrap()).unwrap();
        let (mut bitmap, _) = prepare_image(&source).unwrap();
        let bitmap = bitmap.lock().unwrap();
        let width = i32::from_le_bytes(bitmap[4..8].try_into().unwrap());
        let height = -i32::from_le_bytes(bitmap[8..12].try_into().unwrap());
        assert_eq!(source["width"], width);
        assert_eq!(source["height"], height);
        assert_eq!(bitmap.len(), 124 + width as usize * height as usize * 4);
    }

    #[test]
    fn clipboard_payloads_decode_without_writing_the_users_clipboard() {
        let paths = ["C:\\囍\\α.png", "D:\\鱚\\🎨.png"];
        let (format, bytes) = path_data(&paths, false);
        assert_eq!(format, CF_UNICODETEXT.0 as u32);
        let text: Vec<_> = bytes
            .chunks_exact(2)
            .map(|b| u16::from_le_bytes([b[0], b[1]]))
            .collect();
        assert_eq!(
            String::from_utf16(&text).unwrap(),
            format!("{}\r\n{}\0", paths[0], paths[1])
        );
        let (format, bytes) = path_data(&paths, true);
        assert_eq!(format, CF_HDROP.0 as u32);
        let block = Memory::new(&bytes).unwrap();
        let drop = HDROP(block.handle.0);
        assert_eq!(unsafe { DragQueryFileW(drop, u32::MAX, None) }, 2);
        for (i, path) in paths.iter().enumerate() {
            let mut name = vec![0u16; 260];
            let count = unsafe { DragQueryFileW(drop, i as u32, Some(&mut name)) };
            assert_eq!(String::from_utf16(&name[..count as usize]).unwrap(), *path);
        }
        let mut encoded = Vec::new();
        {
            let mut encoder = png::Encoder::new(&mut encoded, 2, 1);
            encoder.set_color(png::ColorType::Rgba);
            encoder.set_depth(png::BitDepth::Eight);
            encoder
                .write_header()
                .unwrap()
                .write_image_data(&[250, 101, 33, 77, 10, 11, 12, 255])
                .unwrap();
        }
        let mut bitmap = dib(&encoded).unwrap();
        let bitmap = bitmap.lock().unwrap();
        assert_eq!(i32::from_le_bytes(bitmap[8..12].try_into().unwrap()), -1);
        assert_eq!(&bitmap[124..], &[33, 101, 250, 77, 12, 11, 10, 255]);
    }

    #[test]
    fn packed_channels_expand_without_overwriting_unread_pixels() {
        for (color, raw, bgra) in [
            (
                png::ColorType::Rgb,
                &[1, 2, 3, 5, 6, 7][..],
                &[3, 2, 1, 255, 7, 6, 5, 255][..],
            ),
            (
                png::ColorType::GrayscaleAlpha,
                &[1, 79, 5, 0][..],
                &[1, 1, 1, 79, 5, 5, 5, 0][..],
            ),
            (
                png::ColorType::Grayscale,
                &[1, 5][..],
                &[1, 1, 1, 255, 5, 5, 5, 255][..],
            ),
        ] {
            let mut encoded = Vec::new();
            let mut encoder = png::Encoder::new(&mut encoded, 2, 1);
            encoder.set_color(color);
            encoder.set_depth(png::BitDepth::Eight);
            encoder
                .write_header()
                .unwrap()
                .write_image_data(raw)
                .unwrap();
            let mut bitmap = dib(&encoded).unwrap();
            let bytes = bitmap.lock().unwrap();
            assert_eq!(&bytes[124..], bgra);
            assert!(dib(&encoded[..encoded.len() / 2]).is_err());
        }
    }
}
