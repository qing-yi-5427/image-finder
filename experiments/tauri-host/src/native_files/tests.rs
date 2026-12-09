use super::*;
use windows::Win32::{
    System::{
        Com::{CoCreateInstance, CLSCTX_INPROC_SERVER, DVASPECT_CONTENT, FORMATETC, TYMED_HGLOBAL},
        Ole::{ReleaseStgMedium, CF_HDROP},
    },
    UI::Shell::{
        DragQueryFileW, FileOperation, IFileOperation, IShellItem, SHCreateItemFromParsingName,
        FOF_NO_UI, HDROP,
    },
};

#[test]
fn native_drag_exposes_originals_from_two_directories() {
    let _apartment = Apartment::enter().unwrap();
    let root = std::env::temp_dir().join(format!(
        "if-file-drag-{}-{}",
        std::process::id(),
        std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .unwrap()
            .as_nanos()
    ));
    std::fs::create_dir(&root).unwrap();
    let first = root.join("囍.png");
    let other_dir = root.join("鱚");
    std::fs::create_dir(&other_dir).unwrap();
    let second = other_dir.join("🎨.png");
    std::fs::write(&first, b"fixture-one").unwrap();
    std::fs::write(&second, b"fixture-two").unwrap();
    let originals = [first.to_str().unwrap(), second.to_str().unwrap()];
    let object = drag_object(&originals).unwrap();
    let format = FORMATETC {
        cfFormat: CF_HDROP.0,
        dwAspect: DVASPECT_CONTENT.0,
        lindex: -1,
        tymed: TYMED_HGLOBAL.0 as u32,
        ..Default::default()
    };
    unsafe {
        let mut medium = object.GetData(&format).unwrap();
        let items = HDROP(medium.u.hGlobal.0);
        assert_eq!(DragQueryFileW(items, u32::MAX, None), 2);
        for (index, original) in originals.iter().enumerate() {
            let len = DragQueryFileW(items, index as u32, None);
            let mut value = vec![0; len as usize + 1];
            assert_eq!(DragQueryFileW(items, index as u32, Some(&mut value)), len);
            assert_eq!(
                String::from_utf16(&value[..len as usize]).unwrap(),
                *original
            );
        }
        ReleaseStgMedium(&mut medium);
        let destination = root.join("destination");
        std::fs::create_dir(&destination).unwrap();
        let directory: IShellItem =
            SHCreateItemFromParsingName(&HSTRING::from(destination.as_os_str()), None).unwrap();
        let copy: IFileOperation =
            CoCreateInstance(&FileOperation, None, CLSCTX_INPROC_SERVER).unwrap();
        copy.SetOperationFlags(FOF_NO_UI).unwrap();
        copy.CopyItems(&object, &directory).unwrap();
        copy.PerformOperations().unwrap();
        assert!(!copy.GetAnyOperationsAborted().unwrap().as_bool());
        for original in [&first, &second] {
            let transferred = destination.join(original.file_name().unwrap());
            assert_eq!(
                std::fs::read(&transferred).unwrap(),
                std::fs::read(original).unwrap()
            );
            std::fs::remove_file(transferred).unwrap();
        }
        std::fs::remove_dir(destination).unwrap();
    }
    drop(object);
    std::fs::remove_file(first).unwrap();
    std::fs::remove_file(second).unwrap();
    std::fs::remove_dir(other_dir).unwrap();
    std::fs::remove_dir(root).unwrap();
}

#[test]
#[ignore = "requires the generated hidden handler on a private desktop"]
fn default_shell_handler() {
    let _apartment = Apartment::enter().unwrap();
    let root = std::path::PathBuf::from(std::env::var_os("IF_FILE_ACTION_TEST_DIRECTORY").unwrap());
    let file = root.join("fixture.lnk");
    assert!(file.is_file());
    let marker = root.join("received.txt");
    assert!(!marker.exists());
    shell_open(HWND::default(), file.to_str().unwrap()).unwrap();
    for _ in 0..100 {
        if marker.exists() {
            break;
        }
        std::thread::sleep(std::time::Duration::from_millis(40));
    }
    assert_eq!(std::fs::read(marker).unwrap(), b"opened");
}
