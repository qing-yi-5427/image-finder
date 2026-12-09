use rusty_leveldb::{in_memory, DB};
use serde_json::{Map, Value};
use std::{fs, io, path::Path};

const KEYS: [&str; 5] = ["theme", "density", "layout", "thumb", "sidebar"];

fn valid(key: &str, value: &Value) -> bool {
    match key {
        "theme" => matches!(value.as_str(), Some("dark" | "light")),
        "density" => matches!(value.as_str(), Some("compact" | "comfortable")),
        "layout" => matches!(value.as_str(), Some("rows" | "masonry" | "grid")),
        "thumb" | "sidebar" => value.as_f64().is_some_and(|n| n.is_finite() && n > 0.0),
        _ => false,
    }
}

fn level_file(name: &str) -> bool {
    let numeric = |s: &str| !s.is_empty() && s.bytes().all(|b| b.is_ascii_digit());
    name == "CURRENT"
        || name.strip_prefix("MANIFEST-").is_some_and(numeric)
        || name
            .rsplit_once('.')
            .is_some_and(|(n, ext)| numeric(n) && matches!(ext, "log" | "ldb" | "sst"))
}

fn load(store: &Path) -> Result<Map<String, Value>, Box<dyn std::error::Error>> {
    // LevelDB recovery writes a manifest and a log. Run the recovery in memory;
    // the closed Electron profile is opened only through read-only file handles.
    let mut options = in_memory();
    options.create_if_missing = false;
    options.paranoid_checks = true;
    let scratch =
        std::env::temp_dir().join(format!("image-finder-ui-memory-{}", std::process::id()));
    for item in fs::read_dir(store)? {
        let item = item?;
        let name = item.file_name();
        if !level_file(&name.to_string_lossy()) {
            continue;
        }
        if !item.file_type()?.is_file() {
            return Err("Unexpected local preference storage entry".into());
        }
        let mut source = fs::File::open(item.path())?;
        let mut memory = options.env.open_writable_file(&scratch.join(name))?;
        io::copy(&mut source, &mut memory)?;
    }
    let mut db = DB::open(scratch, options)?;
    let snapshot = db.get_snapshot();
    let mut result = Map::new();
    for name in KEYS {
        let mut key = b"_file://\0\x01image-finder.".to_vec();
        key.extend_from_slice(name.as_bytes());
        if let Some(bytes) = db.get_at(&snapshot, &key)? {
            // Chromium stores these ASCII enums and numbers as Latin-1 strings.
            if let Some(text) = bytes.strip_prefix(&[1]) {
                if let Ok(value) = serde_json::from_slice::<Value>(text) {
                    if valid(name, &value) {
                        result.insert(name.to_owned(), value);
                    }
                }
            }
        }
    }
    Ok(result)
}

pub fn read_preferences() -> i32 {
    let mut args = std::env::args_os().skip(2);
    let (Some(store), None) = (args.next(), args.next()) else {
        return 2;
    };
    match load(Path::new(&store)) {
        Ok(settings) => {
            println!("{}", Value::Object(settings));
            0
        }
        Err(error) => {
            eprintln!("Cannot read Electron display preferences: {error}");
            1
        }
    }
}

pub fn bootstrap(profile: &Path) -> String {
    let path = profile.join("imported-display.json");
    let Ok(bytes) = fs::read(path) else {
        return String::new();
    };
    let Ok(mut settings) = serde_json::from_slice::<Map<String, Value>>(&bytes) else {
        return String::new();
    };
    settings.retain(|key, value| valid(key, value));
    format!(
        r#"(() => {{
        if (location.hostname !== "tauri.localhost" || window !== window.top) return;
        for (const [name, value] of Object.entries({})) {{
            const key = "image-finder." + name;
            if (localStorage.getItem(key) === null) localStorage.setItem(key, JSON.stringify(value));
        }}
    }})();"#,
        Value::Object(settings)
    )
}
