#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]
use rusqlite::{Connection, OpenFlags};
use serde::Serialize;
use std::{fs, path::PathBuf};
use tauri::{ipc::Response, State};

struct Library {
    catalog: PathBuf,
    thumbnails: PathBuf,
}
impl Library {
    fn open(&self) -> Result<Connection, String> {
        Connection::open_with_flags(&self.catalog, OpenFlags::SQLITE_OPEN_READ_ONLY)
            .map_err(|error| error.to_string())
    }
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
struct Photo {
    id: String,
    relative_path: String,
    width: i64,
    height: i64,
    favorite: bool,
}
#[tauri::command]
fn gallery(library: State<'_, Library>) -> Result<Vec<Photo>, String> {
    let database = library.open()?;
    let mut query = database.prepare("SELECT id, relative_path, width, height, favorite FROM files_visible WHERE missing=0 ORDER BY added_at DESC, id ASC LIMIT 80").map_err(|e| e.to_string())?;
    let rows = query
        .query_map([], |r| {
            Ok(Photo {
                id: r.get(0)?,
                relative_path: r.get(1)?,
                width: r.get(2)?,
                height: r.get(3)?,
                favorite: r.get(4)?,
            })
        })
        .map_err(|e| e.to_string())?;
    rows.collect::<rusqlite::Result<Vec<_>>>()
        .map_err(|e| e.to_string())
}
#[tauri::command]
fn thumbnail(id: String, library: State<'_, Library>) -> Result<Response, String> {
    let key: String = library
        .open()?
        .query_row(
            "SELECT thumbnail_key FROM files_visible WHERE id=?1 AND missing=0",
            [&id],
            |r| r.get(0),
        )
        .map_err(|_| "Image unavailable")?;
    let digest = key.strip_suffix(".webp").ok_or("Invalid cache entry")?;
    if digest.len() != 64 || !digest.bytes().all(|c| c.is_ascii_hexdigit()) {
        return Err("Invalid cache entry".into());
    }
    let file = fs::canonicalize(library.thumbnails.join(key)).map_err(|_| "Image unavailable")?;
    if !file.starts_with(&library.thumbnails) {
        return Err("Image unavailable".into());
    }
    fs::read(file)
        .map(Response::new)
        .map_err(|_| "Image unavailable".into())
}
fn main() {
    let mut args = std::env::args_os().skip(1);
    let (Some(db), Some(cache), None) = (args.next(), args.next(), args.next()) else {
        return;
    };
    let Ok(catalog) = fs::canonicalize(db) else {
        return;
    };
    let Ok(thumbnails) = fs::canonicalize(cache) else {
        return;
    };
    tauri::Builder::default()
        .manage(Library {
            catalog,
            thumbnails,
        })
        .invoke_handler(tauri::generate_handler![gallery, thumbnail])
        .run(tauri::generate_context!())
        .expect("Windows host failed");
}
